"""Two complete example targets, shipped in the wheel so the getting-started pages need nothing else.

    python -m espilon_probe.examples.toy_target      # a BLE door lock, transactions, 127.0.0.1:41000
    python -m espilon_probe.examples.can_target      # a CAN bus, packets, 127.0.0.1:41001

Each one is a script that uses the public API only (`espilon_probe.bridges.serve` and a class with
the surface `espilon_probe.bridges.Medium` describes): copy one and change the model to write your
own target. Nothing imports them; they hold no secret and listen on loopback unless told otherwise.
"""
