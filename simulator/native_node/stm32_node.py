from enum import IntEnum
from typing import Tuple, override
from os import path
from simulator.environment import simulation_env as sim
from simulator.lora.radio_power_profile import RadioPowerProfile, NucleoWL55PowerProfile
from simulator.native_node.radio_node import RadioNode
from simulator.native_node.stm32wl.hal_enums import HAL_StatusTypeDef
import glob


class Stm32Uart(IntEnum):
    """ The serial port a character was sent on, see STM32Node.on_uart_putchar(). """
    NONE = 0  # printf() of firmware without an __io_putchar(), on the chip this goes nowhere
    USART1 = 1
    USART2 = 2
    LPUART1 = 3


class STM32Node(RadioNode):
    """
    A simulated node running native STM32 code via CFFI.
    """
    _STM32_DIR = path.join(path.dirname(path.realpath(__file__)), 'stm32wl')
    _STM32_HAL_SHIM_DIR = path.join(_STM32_DIR, 'hal_headers')
    _STM32_HAL_STUBS = path.join(_STM32_DIR, 'hal_stubs')
    _STM32_HAL_SOURCES = sorted(glob.glob(f'{_STM32_HAL_STUBS}/*.c'))
    _STM32_FIRMWARE_STDIO = path.join(_STM32_DIR, 'firmware_stdio.h')

    _STM32_RADIO_SHIM_DIR = path.join(_STM32_DIR, 'radio_driver_headers')
    _STM32_RADIO_STUBS = path.join(_STM32_DIR, 'radio_driver_stubs')
    _STM32_RADIO_SOURCES = sorted(glob.glob(f'{_STM32_RADIO_STUBS}/*.c'))

    # Time per byte copied to/from the radio's buffer (HAL_SUBGHZ_Write/ReadBuffer()), at 4 MHz with SPI prescaler 4
    SUBGHZ_TIME_PER_BYTE = 35e-6

    # CPU time per byte sent with HAL_UART_Transmit()
    UART_CPU_TIME_PER_BYTE = (7.38e-3 - 4 * SUBGHZ_TIME_PER_BYTE - 36 * 10 / 115200) / 36


    def __init__(
            self,
            source_file: str,
            extra_source_files: list[str] | None = None,
            include_dirs: list[str] | None = None,
            radio_power_profile: RadioPowerProfile = NucleoWL55PowerProfile(),
            position: Tuple[float, float] = (0.0, 0.0),
            ffi_backend = None,
            boot_delay: float = 0.0,
            uid: Tuple[int, int, int] | None = None,
            uart_cpu_time_per_byte: float = UART_CPU_TIME_PER_BYTE,
            subghz_time_per_byte: float = SUBGHZ_TIME_PER_BYTE,
        ):
        """
        :param uid: The chip's 96-bit unique device ID as three 32-bit words, what firmware reads
            with HAL_GetUIDw0/1/2().
        """
        self._uid = uid
        self.uart_cpu_time_per_byte = uart_cpu_time_per_byte
        self.subghz_time_per_byte = subghz_time_per_byte
        # The order matters: the stubs, then firmware_stdio.h, then the firmware itself.
        sources = [*self._STM32_HAL_SOURCES, self._STM32_FIRMWARE_STDIO, *(extra_source_files or [])]
        hal_includes = [self._STM32_HAL_SHIM_DIR, self._STM32_RADIO_SHIM_DIR]
        if include_dirs:
            hal_includes.extend(include_dirs)
        super().__init__(
            source_file=source_file,
            extra_source_files=sources,
            include_dirs=hal_includes,
            radio_power_profile=radio_power_profile,
            position=position,
            ffi_backend=ffi_backend,
            boot_delay=boot_delay,
        )
        self.radio_initialized = False

    def on_uart_putchar(self, uart_interface: int, char: str) -> None:
        """
        Called for every character the firmware sends over a serial port, at the simulation time
        it starts sending it. Prints it by default, override to capture the output.

        :param uart_interface: A Stm32Uart: which serial port, NONE for printf() output of
            firmware that has no __io_putchar().
        :param char: The character, bytes are decoded as Latin-1.
        """
        print(char, end='')

    @override
    def setup_callbacks(self):
        super().setup_callbacks()

        # Firmware never returns from main(), the HAL stubs use this to stop it when the
        # simulation is over.
        @self.export('int(void)')
        def sim_is_finished() -> int: # pyright: ignore[reportUnusedFunction]
            return int(sim.is_finished())

        @self.export('uint32_t(int)')
        def sim_stm32_uid(word: int) -> int: # pyright: ignore[reportUnusedFunction]
            uid = self._uid or (self.radio._radio_id, 0xDEADBEEF, 0x12345678)
            return uid[word] & 0xFFFFFFFF

        # How long HAL_SUBGHZ_WriteBuffer() / ReadBuffer() of this many bytes keep the firmware busy [s].
        @self.export('double(int)')
        def sim_stm32_subghz_buffer_time(size: int) -> float: # pyright: ignore[reportUnusedFunction]
            return size * self.subghz_time_per_byte

        # HAL_UART_Transmit() and printf() hand their bytes over here. Returns how long the
        # firmware is busy sending them [s], a negative wire_time means it takes no time.
        @self.export('double(int, uint8_t*, int, double)')
        def sim_stm32_uart_transmit(uart: int, data, size: int, wire_time: float) -> float: # pyright: ignore[reportUnusedFunction]
            for byte in self.buffer(data, size)[:]:
                self.on_uart_putchar(uart, bytes([byte]).decode('latin-1'))
            if wire_time < 0:
                return 0.0
            return wire_time + size * self.uart_cpu_time_per_byte
