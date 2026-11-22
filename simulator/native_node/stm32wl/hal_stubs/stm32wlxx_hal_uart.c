#include <stdarg.h>
#include <stdio.h>
#include "stm32wlxx.h"
#include "stm32wlxx_hal_def.h"
#include "stm32wlxx_hal_uart.h"

/* ---- Serial ports ----------------------------------------------------------------------------
 *
 * HAL_UART_Transmit() hands every byte to the Python side (STM32Node.on_uart_putchar()) and
 * then blocks the firmware for as long as the real UART needs to send them, plus the CPU time
 * the firmware spends per byte (see STM32Node.uart_cpu_time_per_byte). Like the real HAL it
 * returns only once the last byte has left.
 *
 * printf(), puts() and putchar() in the firmware go through the firmware's own __io_putchar(),
 * as they do on the chip with newlib's _write(), see firmware_stdio.h. Firmware without an
 * __io_putchar() prints straight to the Python side without taking any time (on the chip its
 * output would go nowhere).
 */

/* UART numbers for STM32Node.on_uart_putchar(), see Stm32Uart in stm32_node.py. */
#define SIM_STM32_UART_NONE    0
#define SIM_STM32_UART_USART1  1
#define SIM_STM32_UART_USART2  2
#define SIM_STM32_UART_LPUART1 3

/* In native_node.c. sim_stm32_uart_transmit() and sim_is_finished() are Python callbacks
   (stm32_node.py), cffi declares those itself. */
void sim_sleep(double duration);
void sim_exit(void);

/* The firmware's character output, optional. */
int __io_putchar(int ch) __attribute__((weak));

static int sim_stm32_uart_number(const void *instance)
{
    if (instance == (const void *)USART1) return SIM_STM32_UART_USART1;
    if (instance == (const void *)USART2) return SIM_STM32_UART_USART2;
    if (instance == (const void *)LPUART1) return SIM_STM32_UART_LPUART1;
    return SIM_STM32_UART_NONE;
}

/* Bits on the line per character: a start bit, the data bits (including parity) and the stop bits. */
static double sim_stm32_uart_bits_per_char(const UART_InitTypeDef *init)
{
    double bits = 1.0;
    switch (init->WordLength) {
        case UART_WORDLENGTH_7B: bits += 7; break;
        case UART_WORDLENGTH_9B: bits += 9; break;
        default:                 bits += 8; break;
    }
    switch (init->StopBits) {
        case UART_STOPBITS_0_5: bits += 0.5; break;
        case UART_STOPBITS_1_5: bits += 1.5; break;
        case UART_STOPBITS_2:   bits += 2;   break;
        default:                bits += 1;   break;
    }
    return bits;
}

HAL_StatusTypeDef HAL_UART_Transmit(UART_HandleTypeDef *huart, const uint8_t *pData, uint16_t Size, uint32_t Timeout)
{
    UNUSED(Timeout);
    if (huart == NULL || pData == NULL || Size == 0) {
        return HAL_ERROR;
    }
    double wire_time = 0.0;
    if (huart->Init.BaudRate > 0) {
        wire_time = Size * sim_stm32_uart_bits_per_char(&huart->Init) / huart->Init.BaudRate;
    }
    double busy = sim_stm32_uart_transmit(sim_stm32_uart_number(huart->Instance), (uint8_t *)pData, Size, wire_time);
    if (busy > 0.0) {
        sim_sleep(busy);
        if (sim_is_finished()) {
            sim_exit();
        }
    }
    return HAL_OK;
}

/* ---- printf() and friends, see firmware_stdio.h ------------------------------------------- */

static void sim_stm32_stdout_char(char c)
{
    if (__io_putchar) {
        __io_putchar((unsigned char)c);
    } else {
        sim_stm32_uart_transmit(SIM_STM32_UART_NONE, (uint8_t *)&c, 1, -1.0);
    }
}

int sim_stm32_vprintf(const char *format, va_list args)
{
    char buffer[1024];
    int length = vsnprintf(buffer, sizeof(buffer), format, args);
    int shown = length < (int)sizeof(buffer) ? length : (int)sizeof(buffer) - 1;
    for (int i = 0; i < shown; i++) {
        sim_stm32_stdout_char(buffer[i]);
    }
    return length;
}

int sim_stm32_printf(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    int length = sim_stm32_vprintf(format, args);
    va_end(args);
    return length;
}

int sim_stm32_puts(const char *s)
{
    while (*s) {
        sim_stm32_stdout_char(*s++);
    }
    sim_stm32_stdout_char('\n');
    return 1;
}

int sim_stm32_putchar(int c)
{
    sim_stm32_stdout_char((char)c);
    return c;
}
