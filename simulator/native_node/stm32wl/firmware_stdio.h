/*
 * Compiled in right before the firmware's own sources (after the HAL stubs), see STM32Node.
 *
 * On the chip printf() ends up in newlib's _write(), which calls the firmware's __io_putchar()
 * for every character, which usually sends it with HAL_UART_Transmit(). The native build
 * would print through the host's C library instead, so here the firmware's printf(), puts()
 * and putchar() are pointed at stand-ins that call __io_putchar() (hal_stubs/stm32wlxx_hal_uart.c).
 * That way printing takes as long as it does on the chip and reaches STM32Node.on_uart_putchar().
 * The HAL stubs come before this file, so their own messages still go straight to the host.
 */
#include <stdarg.h>
#include <stdio.h>

int sim_stm32_printf(const char *format, ...);
int sim_stm32_vprintf(const char *format, va_list args);
int sim_stm32_puts(const char *s);
int sim_stm32_putchar(int c);

#define printf(...) sim_stm32_printf(__VA_ARGS__)
#define vprintf(format, args) sim_stm32_vprintf(format, args)
#define puts(s) sim_stm32_puts(s)
#undef putchar
#define putchar(c) sim_stm32_putchar(c)
