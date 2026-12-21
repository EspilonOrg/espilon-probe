idf_component_register(SRCS "uart_console.c"
                       INCLUDE_DIRS "")

# Console line variant, chosen at configure time (see README.md "Build / flash"):
#   idf.py -B build-uart0 -DCONSOLE_ON_UART0=1 build
# A plain `-DCONSOLE_ON_UART0` is not a valid CMake definition, and a CMake cache variable is not a
# C macro: without this block the `#ifdef CONSOLE_ON_UART0` in uart_console.c can never be reached.
# Build each variant in its own build directory: the cache variable persists in a build tree.
if(CONSOLE_ON_UART0)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE CONSOLE_ON_UART0=1)
endif()
