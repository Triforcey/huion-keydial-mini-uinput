"""Tests for dial/button scroll bindings."""

import asyncio

import pytest

from huion_keydial_mini.config import Config
from huion_keydial_mini.hid_parser import EventType, InputEvent
from huion_keydial_mini.keybind_manager import (
    KeybindManager,
    KeybindAction,
    EventType as BindEventType,
    is_scroll_action,
)
from huion_keydial_mini.uinput_handler import SCROLL_AXIS_MAP, UInputHandler


def _make_manager(dial_settings: dict) -> KeybindManager:
    """Create a keybind manager with the given dial settings."""
    return KeybindManager(config=Config({'dial_settings': dial_settings}))


class TestScrollActionDetection:
    """Tests for scroll action name detection."""

    @pytest.mark.keybind_manager
    def test_is_scroll_action_valid(self):
        """Valid scroll action names are detected."""
        for name in ('SCROLL_UP', 'SCROLL_DOWN', 'SCROLL_LEFT', 'SCROLL_RIGHT'):
            assert is_scroll_action(name)

    @pytest.mark.keybind_manager
    def test_is_scroll_action_case_insensitive(self):
        """Scroll detection is case-insensitive and tolerates whitespace."""
        assert is_scroll_action('scroll_up')
        assert is_scroll_action('  Scroll_Down ')

    @pytest.mark.keybind_manager
    def test_is_scroll_action_rejects_keys(self):
        """Keyboard key names are not scroll actions."""
        assert not is_scroll_action('KEY_VOLUMEUP')
        assert not is_scroll_action('KEY_UP')
        assert not is_scroll_action('')
        assert not is_scroll_action(None)


class TestScrollDialBindings:
    """Tests for scroll bindings loaded from dial settings."""

    @pytest.mark.keybind_manager
    def test_dial_scroll_binding_loads_as_scroll_type(self):
        """DIAL_CW/CCW bound to scroll names produce scroll actions."""
        manager = _make_manager({
            'DIAL_CW': 'SCROLL_UP',
            'DIAL_CCW': 'SCROLL_DOWN',
        })

        assert manager.keybind_map['DIAL_CW'].type == BindEventType.SCROLL
        assert manager.keybind_map['DIAL_CW'].keys == ['SCROLL_UP']
        assert manager.keybind_map['DIAL_CCW'].type == BindEventType.SCROLL
        assert manager.keybind_map['DIAL_CCW'].keys == ['SCROLL_DOWN']

    @pytest.mark.keybind_manager
    def test_dial_key_binding_still_keyboard(self):
        """Dial bindings to regular keys remain keyboard actions."""
        manager = _make_manager({'DIAL_CW': 'KEY_VOLUMEUP'})

        assert manager.keybind_map['DIAL_CW'].type == BindEventType.KEYBOARD
        assert manager.keybind_map['DIAL_CW'].keys == ['KEY_VOLUMEUP']

    @pytest.mark.keybind_manager
    def test_scroll_binding_serialization_round_trip(self):
        """Scroll actions serialize and deserialize without losing type."""
        manager = _make_manager({'DIAL_CW': 'SCROLL_UP'})
        action = manager.keybind_map['DIAL_CW']

        restored = KeybindAction.from_dict(action.to_dict())
        assert restored.type == BindEventType.SCROLL
        assert restored.keys == ['SCROLL_UP']


class TestScrollAxisMap:
    """Tests for scroll action to EV_REL axis mapping."""

    def test_vertical_scroll_maps_to_rel_wheel(self):
        import evdev
        assert SCROLL_AXIS_MAP['SCROLL_UP'] == (evdev.ecodes.REL_WHEEL, 1)
        assert SCROLL_AXIS_MAP['SCROLL_DOWN'][0] == evdev.ecodes.REL_WHEEL
        assert SCROLL_AXIS_MAP['SCROLL_DOWN'][1] == -1

    def test_horizontal_scroll_maps_to_rel_hwheel(self):
        import evdev
        assert SCROLL_AXIS_MAP['SCROLL_LEFT'][0] == evdev.ecodes.REL_HWHEEL
        assert SCROLL_AXIS_MAP['SCROLL_LEFT'][1] == -1
        assert SCROLL_AXIS_MAP['SCROLL_RIGHT'][0] == evdev.ecodes.REL_HWHEEL
        assert SCROLL_AXIS_MAP['SCROLL_RIGHT'][1] == 1


class _FakeUInputDevice:
    """Records EV_* writes so scroll emission can be verified."""

    def __init__(self):
        self.writes = []

    def write(self, event_type, code, value):
        self.writes.append((event_type, code, value))

    def syn(self):
        self.writes.append(('SYN', None, None))


class TestScrollEventEmission:
    """Tests for scroll event emission in the uinput handler."""

    def _make_handler(self, dial_settings: dict) -> UInputHandler:
        """Create a handler without opening a real uinput device."""
        manager = _make_manager(dial_settings)
        handler = UInputHandler.__new__(UInputHandler)
        handler.config = manager.config
        handler.keybind_manager = manager
        handler.device = _FakeUInputDevice()
        return handler

    @staticmethod
    def _dial_tick(direction_key: str, press: bool) -> InputEvent:
        """Build a dial rotation tick event like hid_parser emits."""
        return InputEvent(
            event_type=EventType.KEY_PRESS if press else EventType.KEY_RELEASE,
            key_code=direction_key,
            direction=1 if direction_key == 'DIAL_CW' else -1,
            value=1,
            raw_data=bytearray(8),
        )

    @staticmethod
    def _scroll(handler: UInputHandler, action_id: str, tick: InputEvent):
        """Run one async scroll action to completion."""
        asyncio.run(handler._send_scroll_action(
            handler.keybind_manager.get_action(action_id), tick,
        ))

    def test_press_tick_emits_wheel_event(self):
        """A dial press tick emits one REL_WHEEL step."""
        import evdev

        handler = self._make_handler({'DIAL_CW': 'SCROLL_UP'})
        self._scroll(handler, 'DIAL_CW', self._dial_tick('DIAL_CW', press=True))

        writes = [(t, c, v) for t, c, v in handler.device.writes if t != 'SYN']
        assert writes == [(evdev.ecodes.EV_REL, evdev.ecodes.REL_WHEEL, 1)]

    def test_release_tick_does_not_scroll(self):
        """The paired release tick must not double-scroll."""
        handler = self._make_handler({'DIAL_CCW': 'SCROLL_DOWN'})
        self._scroll(handler, 'DIAL_CCW', self._dial_tick('DIAL_CCW', press=False))
        assert handler.device.writes == []

    def test_horizontal_scroll_uses_hwheel(self):
        """SCROLL_LEFT emits a negative REL_HWHEEL step."""
        import evdev

        handler = self._make_handler({'DIAL_CW': 'SCROLL_LEFT'})
        self._scroll(handler, 'DIAL_CW', self._dial_tick('DIAL_CW', press=True))

        writes = [(t, c, v) for t, c, v in handler.device.writes if t != 'SYN']
        assert writes == [(evdev.ecodes.EV_REL, evdev.ecodes.REL_HWHEEL, -1)]

    def test_unknown_scroll_action_ignored(self):
        """An unrecognized scroll name emits nothing."""
        handler = self._make_handler({'DIAL_CW': 'SCROLL_UP'})
        action = handler.keybind_manager.get_action('DIAL_CW')
        action.keys = ['SCROLL_SIDEWAYS']
        self._scroll(handler, 'DIAL_CW', self._dial_tick('DIAL_CW', press=True))
        assert handler.device.writes == []
