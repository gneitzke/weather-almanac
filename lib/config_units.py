""" One canonical spelling for the console's [Units] settings.

Kept out of lib/config.py so that file stays mergeable with upstream
(tests/test_mergeability_guard.py). Called once from main.py's build_config.
"""


def canonical_units(config):
    """ Make every [Units] value its canonical spelling, stripped and lower
    case, in memory. Every unit name the console knows is lower case ('f',
    'in', 'mph', 'inhg', ...), and its consumers (the observation converter,
    derived variables, the barograph, the Almanac emitter) compare them
    exactly: a hand-edited 'IN' skipped the conversion and published
    millimetres under an inch label. Returns the options it changed. """
    changed = []
    try:
        options = config.options('Units')
    except Exception:                                                  # noqa: BLE001
        return changed
    for option in options:
        try:
            value = config.get('Units', option)
        except Exception:                                              # noqa: BLE001
            continue
        if isinstance(value, str) and value.strip().lower() != value:
            config.set('Units', option, value.strip().lower())
            changed.append(option)
    return changed
