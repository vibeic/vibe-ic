"""Connector wire names alone do not make a design a USB device.

Reproduced on a real input set: an accessory identification part whose
documents describe the connector it sits on (VBUS, and the D+/D- pair of the
cable) was named "Universal Serial Bus (USB 2.0)" and given the USB 2.0
protocol content. Charger detectors, cable ID parts, ESD and power switches
on a USB connector all name these wires; a USB device or PHY specification
also states its protocol (NRZI line code, endpoints, the host controller).

chip-AGNOSTIC: synthetic prose.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from usb_protocol_synth import is_usb  # noqa: E402

CONNECTOR_ONLY = ("The part sits on the accessory connector. VBUS supplies the load "
                  "switch; the D+ and D- lines pass through unchanged to the host.")
USB_SPEC = ("USB 2.0 full-speed device. Packets on the D+/D- pair use NRZI line coding "
            "with bit stuffing; VBUS powers the transceiver; each endpoint has a FIFO.")


def test_connector_wire_names_alone_are_not_a_usb_device():
    assert is_usb(CONNECTOR_ONLY) is False


def test_a_usb_protocol_specification_is_still_a_usb_device():
    assert is_usb(USB_SPEC) is True


def test_the_runner_uses_the_same_rule():
    source = (Path(__file__).resolve().parents[1] / "phase1_doc_one_shot_runner.py").read_text()
    assert '("D+" in _spi_blob and "D-" in _spi_blob' not in source
