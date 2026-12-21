/*
 * gatt_peripheral.c - real-hardware counterpart of the virtual GATT reference model.
 *
 * This firmware is a port of conformance/gatt_server.py over the shared attribute table
 * conformance/ble_attrs.py, as a NimBLE peripheral. ONE source builds for the classic ESP32
 * (Xtensa) and the ESP32-C6 (RISC-V); nothing below depends on the target.
 *
 *   - advertises as `probe-gatt`, connectable, with manufacturer data company id 0xFFFF (reserved
 *     for tests) followed by the ASCII bytes `pilot`;
 *   - two vendor primary services (`...-0001` Device Info, `...-0010` Lock), three characteristics:
 *       fw_version `...-0002`  read                      -> b"pilot-1"
 *       unlock     `...-0011`  write, write-without-resp -> the correct key unlocks, a wrong key no-ops
 *       secret     `...-0012`  read                      -> b"\x00\x00\x00\x00" until unlocked, then
 *                                                           b"pilot-secret"
 *   - the ATT errors come from the STATIC permissions, enforced by the stack before any callback
 *     runs: a read of `unlock` is 0x02 Read Not Permitted, a write of `fw_version` or `secret` is
 *     0x03 Write Not Permitted. No app error code, no SMP, no pairing;
 *   - the unlocked state belongs to the connection: it is cleared on every connect and every
 *     disconnect, so a fresh link always starts locked;
 *   - one link at a time (CONFIG_BT_NIMBLE_MAX_CONNECTIONS=1): advertising stops while connected and
 *     resumes on disconnect.
 *
 * Every value is <= 20 bytes (single-characteristic scope: no Read Blob, no notifications, no CCCD).
 * No flag, no challenge content. Handles are assigned by the stack (GAP 0x1800 and GATT 0x1801 come
 * first); the conformance real leg keys characteristics by UUID, see README.md.
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "esp_log.h"
#include "host/ble_hs.h"
#include "host/util/util.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"
#include "nvs_flash.h"
#include "services/gap/ble_svc_gap.h"
#include "services/gatt/ble_svc_gatt.h"

static const char *TAG = "probe-gatt";

/* Mirror ble_attrs.py exactly. */
static const char DEVICE_NAME[] = "probe-gatt";
static const uint8_t FW_VERSION[] = {'p', 'i', 'l', 'o', 't', '-', '1'};
static const uint8_t LOCKED_SENTINEL[] = {0x00, 0x00, 0x00, 0x00};
static const uint8_t SECRET_VALUE[] = {'p', 'i', 'l', 'o', 't', '-', 's', 'e', 'c', 'r', 'e', 't'};
static const uint8_t UNLOCK_KEY[] = {0x01, 0x02, 0x03, 0x04};

/* Manufacturer-specific AD payload: company id 0xFFFF (little endian), then "pilot". */
static const uint8_t MFG_DATA[] = {0xff, 0xff, 'p', 'i', 'l', 'o', 't'};

/* 128-bit vendor UUIDs 0000xxxx-e5b1-4f00-9c00-70726f626500 (ble_attrs.uuid), little-endian bytes:
 * the tail "70726f626500" first (reversed), then 9c00, 4f00, e5b1, and the 16-bit short last. */
#define PROBE_UUID128(short16)                                                            \
    BLE_UUID128_INIT(0x00, 0x65, 0x62, 0x6f, 0x72, 0x70, 0x00, 0x9c, 0x00, 0x4f, 0xb1, 0xe5, \
                     (uint8_t)((short16) & 0xff), (uint8_t)((short16) >> 8), 0x00, 0x00)

static const ble_uuid128_t UUID_SVC_DEVINFO = PROBE_UUID128(0x0001);
static const ble_uuid128_t UUID_FW_VERSION  = PROBE_UUID128(0x0002);
static const ble_uuid128_t UUID_SVC_LOCK    = PROBE_UUID128(0x0010);
static const ble_uuid128_t UUID_UNLOCK      = PROBE_UUID128(0x0011);
static const ble_uuid128_t UUID_SECRET      = PROBE_UUID128(0x0012);

/* The C analogue of GattServer.unlocked, scoped to the single connection. Written only from the
 * NimBLE host task (GAP events and attribute access both run there), so no lock is needed. */
static bool s_unlocked = false;

static uint8_t s_own_addr_type;

static void advertise(void);

static int append(struct ble_gatt_access_ctxt *ctxt, const uint8_t *data, size_t len)
{
    return os_mbuf_append(ctxt->om, data, len) == 0 ? 0 : BLE_ATT_ERR_INSUFFICIENT_RES;
}

/* Port of GattServer.read for fw_version. Only reads reach here: the characteristic has no WRITE
 * flag, so the stack answers a write with 0x03 Write Not Permitted itself. */
static int fw_version_access(uint16_t conn_handle, uint16_t attr_handle,
                             struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    if (ctxt->op != BLE_GATT_ACCESS_OP_READ_CHR) {
        return BLE_ATT_ERR_UNLIKELY;
    }
    return append(ctxt, FW_VERSION, sizeof(FW_VERSION));
}

/* Port of GattServer.write for unlock. Only writes reach here (Write Request or Write Command): the
 * characteristic has no READ flag, so the stack answers a read with 0x02 Read Not Permitted. The
 * correct key unlocks; any other value, of any length, is acknowledged and changes nothing, so a
 * later correct-key write still unlocks (the retry-with-the-right-key path). */
static int unlock_access(uint16_t conn_handle, uint16_t attr_handle,
                         struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    if (ctxt->op != BLE_GATT_ACCESS_OP_WRITE_CHR) {
        return BLE_ATT_ERR_UNLIKELY;
    }
    uint8_t buf[sizeof(UNLOCK_KEY)];
    uint16_t len = 0;
    if (OS_MBUF_PKTLEN(ctxt->om) == sizeof(UNLOCK_KEY) &&
        ble_hs_mbuf_to_flat(ctxt->om, buf, sizeof(buf), &len) == 0 &&
        len == sizeof(UNLOCK_KEY) && memcmp(buf, UNLOCK_KEY, sizeof(UNLOCK_KEY)) == 0) {
        if (!s_unlocked) {
            ESP_LOGI(TAG, "unlocked (conn %u)", conn_handle);
        }
        s_unlocked = true;
    }
    return 0;
}

/* Port of GattServer.read for secret: the staged value ONLY after a correct-key unlock on THIS
 * connection, else the locked sentinel. Never the value before the gated write. */
static int secret_access(uint16_t conn_handle, uint16_t attr_handle,
                         struct ble_gatt_access_ctxt *ctxt, void *arg)
{
    if (ctxt->op != BLE_GATT_ACCESS_OP_READ_CHR) {
        return BLE_ATT_ERR_UNLIKELY;
    }
    if (s_unlocked) {
        return append(ctxt, SECRET_VALUE, sizeof(SECRET_VALUE));
    }
    return append(ctxt, LOCKED_SENTINEL, sizeof(LOCKED_SENTINEL));
}

/* The table of ble_attrs.py, in its order. No descriptor, no CCCD. */
static const struct ble_gatt_svc_def SERVICES[] = {
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &UUID_SVC_DEVINFO.u,
        .characteristics = (struct ble_gatt_chr_def[]) {
            {
                .uuid = &UUID_FW_VERSION.u,
                .access_cb = fw_version_access,
                .flags = BLE_GATT_CHR_F_READ,
            },
            {0},
        },
    },
    {
        .type = BLE_GATT_SVC_TYPE_PRIMARY,
        .uuid = &UUID_SVC_LOCK.u,
        .characteristics = (struct ble_gatt_chr_def[]) {
            {
                .uuid = &UUID_UNLOCK.u,
                .access_cb = unlock_access,
                .flags = BLE_GATT_CHR_F_WRITE | BLE_GATT_CHR_F_WRITE_NO_RSP,
            },
            {
                .uuid = &UUID_SECRET.u,
                .access_cb = secret_access,
                .flags = BLE_GATT_CHR_F_READ,
            },
            {0},
        },
    },
    {0},
};

static int gap_event(struct ble_gap_event *event, void *arg)
{
    switch (event->type) {
    case BLE_GAP_EVENT_CONNECT:
        /* A fresh link always starts locked. */
        s_unlocked = false;
        if (event->connect.status == 0) {
            ESP_LOGI(TAG, "connected (conn %u), locked", event->connect.conn_handle);
        } else {
            ESP_LOGW(TAG, "connection failed; status=%d", event->connect.status);
            advertise();
        }
        return 0;
    case BLE_GAP_EVENT_DISCONNECT:
        /* The unlocked state dies with the link: this is what makes a reconnect start locked. */
        s_unlocked = false;
        ESP_LOGI(TAG, "disconnected; reason=0x%x, relocked", event->disconnect.reason);
        advertise();
        return 0;
    case BLE_GAP_EVENT_ADV_COMPLETE:
        advertise();
        return 0;
    default:
        return 0;
    }
}

static void advertise(void)
{
    struct ble_hs_adv_fields fields;
    memset(&fields, 0, sizeof(fields));
    fields.flags = BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP;
    fields.name = (const uint8_t *)DEVICE_NAME;
    fields.name_len = (uint8_t)strlen(DEVICE_NAME);
    fields.name_is_complete = 1;
    fields.mfg_data = MFG_DATA;
    fields.mfg_data_len = sizeof(MFG_DATA);

    int rc = ble_gap_adv_set_fields(&fields);
    if (rc != 0) {
        ESP_LOGE(TAG, "advertising data refused; rc=%d", rc);
        return;
    }

    struct ble_gap_adv_params params;
    memset(&params, 0, sizeof(params));
    params.conn_mode = BLE_GAP_CONN_MODE_UND;
    params.disc_mode = BLE_GAP_DISC_MODE_GEN;
    rc = ble_gap_adv_start(s_own_addr_type, NULL, BLE_HS_FOREVER, &params, gap_event, NULL);
    if (rc != 0 && rc != BLE_HS_EALREADY) {
        ESP_LOGE(TAG, "advertising did not start; rc=%d", rc);
    }
}

static void on_sync(void)
{
    int rc = ble_hs_util_ensure_addr(0);
    if (rc == 0) {
        rc = ble_hs_id_infer_auto(0, &s_own_addr_type);
    }
    if (rc != 0) {
        ESP_LOGE(TAG, "no usable BLE address; rc=%d", rc);
        return;
    }
    uint8_t addr[6] = {0};
    ble_hs_id_copy_addr(s_own_addr_type, addr, NULL);
    /* The address the central sees, most significant byte first: `probe --backend hci --target`. */
    ESP_LOGI(TAG, "advertising as %s, address %02X:%02X:%02X:%02X:%02X:%02X (%s), mfg ffff+pilot",
             DEVICE_NAME, addr[5], addr[4], addr[3], addr[2], addr[1], addr[0],
             s_own_addr_type == BLE_OWN_ADDR_PUBLIC ? "public" : "random");
    advertise();
}

static void on_reset(int reason)
{
    ESP_LOGW(TAG, "host reset; reason=%d", reason);
}

static void host_task(void *param)
{
    nimble_port_run();            /* returns only on nimble_port_stop() */
    nimble_port_freertos_deinit();
}

void app_main(void)
{
    /* NVS holds the radio's PHY calibration data. Application data partition only. */
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    ESP_ERROR_CHECK(nimble_port_init());
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = on_reset;

    ble_svc_gap_init();
    ble_svc_gatt_init();
    ESP_ERROR_CHECK(ble_gatts_count_cfg(SERVICES) == 0 ? ESP_OK : ESP_FAIL);
    ESP_ERROR_CHECK(ble_gatts_add_svcs(SERVICES) == 0 ? ESP_OK : ESP_FAIL);
    ESP_ERROR_CHECK(ble_svc_gap_device_name_set(DEVICE_NAME) == 0 ? ESP_OK : ESP_FAIL);

    nimble_port_freertos_init(host_task);
}
