""" A hand-edited unit such as 'IN' or ' in ' is the same unit. The console's
consumers compare unit names exactly (the observation converter, derived
variables, the barograph, the Almanac emitter), so the config is given one
canonical spelling when it is loaded (2026-12-16 review: 'IN' skipped the
rain conversion and published millimetres under an inch label). """
import configparser

import pytest

from lib import config_units as wfp_config
from lib import observation_format as observation


def _cfg(**units):
    c = configparser.ConfigParser()
    c.optionxform = str
    c.read_dict({'Units': units})
    return c


def test_units_are_canonical_once_loaded():
    c = _cfg(Temp='F', Precip=' IN ', Pressure='INHG', Wind='mph')
    assert sorted(wfp_config.canonical_units(c)) == ['Precip', 'Pressure', 'Temp']
    assert dict(c['Units']) == {'Temp': 'f', 'Precip': 'in', 'Pressure': 'inhg', 'Wind': 'mph'}


@pytest.mark.parametrize('spelling', ['in', 'IN', ' in ', 'In'])
def test_rain_converts_whatever_the_spelling(spelling):
    c = _cfg(Precip=spelling)
    wfp_config.canonical_units(c)
    out = observation.units([5.08, 'mm'], c['Units']['Precip'])
    assert round(out[0], 2) == 0.20 and out[1].strip() == 'in'


def test_a_config_without_units_is_left_alone():
    c = configparser.ConfigParser()
    assert wfp_config.canonical_units(c) == []
