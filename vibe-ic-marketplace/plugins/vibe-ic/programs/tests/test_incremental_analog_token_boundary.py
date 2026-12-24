"""A generic incremental digital operation does not declare an ADC."""
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from spec_analog_iface_extract import extract

def conv(text):
    return [x for x in extract(text) if x['kind']=='analog_converter']

@pytest.mark.parametrize('text',[
    'A 16-bit counter generates values in an incremental manner.',
    'Generate a stream of incremental 12-bit words with a serial shift register.',
    'The incremental approach to the 32-bit digital datapath saves registers.',
    'Incremental 8-bit updates from a digital memory.',
])
def test_generic_increment_is_not_analog(text):
    assert conv(text)==[]

@pytest.mark.parametrize('text',[
    'A 12-bit incremental ADC samples the analog input.',
    'The incremental delta-sigma topology has 16-bit resolution.',
    'A 14-bit incremental converter digitizes the sensor voltage.',
    'An ADC of 10-bit resolution performs incremental conversion.',
    'The SAR converter has 8-bit resolution.',
])
def test_explicit_converter_architecture_is_preserved(text):
    assert len(conv(text))==1
    assert conv(text)[0]['converter']=='ADC'
