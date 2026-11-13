from simulator.lora.radio_config import LoraConfig
from abc import ABC, abstractmethod

class RadioPowerProfile(ABC):
    """
        Abstract base class for defining radio power profiles in a LoRa simulation. Different
        radios can have different power consumption characteristics for various operations which
        can be modeled by implementing this interface.

        Alternatively, you can extend on of the provided profiles if your radio is similar to an
        existing one.
    """
    def disabled_power(self) -> float:
        """
            The power consumption in watts when the radio is disabled/turned off. This is the only
            non-abstract method in this class and set to 0 by default.

            :return: The power consumption in watts.
        """
        return 0.0

    def rx_done_delay(self, config: LoraConfig) -> float:
        """
            Get the time in seconds from the end of a transmission to the receiver being done
            with the packet (RxDone): the receiver keeps receiving, and drawing receive power,
            that much longer than the transmitter transmits. Defaults to 0.

            :param config: The radio configuration the packet was received with.
            :return: The delay in seconds.
        """
        return 0.0

    def tcxo_startup_power(self) -> float:
        """
            The power consumption in watts while the radio waits for its TCXO to start up before
            it can transmit or receive. Only radios clocked from a TCXO that the radio powers
            itself do this (an SX126x after SetDio3AsTcxoCtrl). Defaults to the standby power.

            :return: The power consumption in watts.
        """
        return self.standby_power()

    @abstractmethod
    def standby_startup_time(self) -> float:
        """
            Get the time in seconds it takes for the radio to power up and be ready to enter
            standby mode.

            :return: The standby startup time in seconds.
        """
        pass

    @abstractmethod
    def standby_power(self) -> float:
        """
            Get the power consumption in watts when the radio is in standby mode.

            :return: The power consumption in watts.
        """
        pass

    @abstractmethod
    def tx_startup_time(self, power: float|int, config: LoraConfig) -> float:
        """
            Get the time in seconds it takes for the radio to power up and be ready to transmit.
            The radio draws tx_power() for this long before the packet goes on the air, so a
            transmission lasts this plus the packet's air time.

            Practically this value is measured as the difference between how long we expect the
            radio to be running according to the `estimate_air_time` function and how long the
            radio is actually consuming full TX power.

            This delay accounts for the time taken to power up the radio hardware or for power to
            stabilize. In our experience this time can vary ever so slightly based on the bandwidth
            used, thought this is so minimal you could reasonably ignore it if you wanted to and
            just provide a constant value instead.

            :return: The transmit startup time in seconds.
        """
        pass

    @abstractmethod
    def tx_power(self, power: float|int, config: LoraConfig) -> float:
        """
            Get the power consumption in watts when transmitting at the specified power level in
            dBm.

            :param power_dbm: The transmit power level in dBm.
            :param config: The radio configuration being used for transmission.
            :return: The power consumption in watts.
        """
        pass

    @abstractmethod
    def rx_power(self, config: LoraConfig) -> float:
        """
            Get the power consumption in watts when receiving at the specified radio configuration.

            :param config: The radio configuration being used for receiving.
            :return: The power consumption in watts.
        """
        pass


# Imported at the bottom so the submodules can import RadioPowerProfile from this package.
from simulator.lora.radio_power_profile.stm32wl55_datasheet import Stm32WL55DatasheetPowerProfile
from simulator.lora.radio_power_profile.stm32wl55 import Stm32WL55PowerProfile
from simulator.lora.radio_power_profile.nucleowl55 import NucleoWL55PowerProfile
from simulator.lora.radio_power_profile.ews import EwsSensorPowerProfile

