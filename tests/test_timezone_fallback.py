"""Source calendars must remain portable without an installed IANA database."""
import sys
from pathlib import Path
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
import unittest
from datetime import timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfoNotFoundError

from core.memory.TemporalMemory import TemporalMemory
from services.MemoryService import ApiError, current_time_context, validate_retrieval_settings


OBSERVED = 1793061000000  # 2026-10-27T00:30:00Z


class TimezoneFallbackTests(unittest.TestCase):
    def test_utc_aliases_do_not_need_iana_database(self):
        with patch('zoneinfo.ZoneInfo', side_effect=ZoneInfoNotFoundError) as lookup:
            for zone in ('UTC', 'utc', 'GMT', 'Z', 'Etc/UTC', 'Etc/GMT'):
                with self.subTest(zone=zone):
                    period = TemporalMemory.parse('yesterday', OBSERVED, zone)
                    self.assertEqual((period['precision'], period['eventStart'], period['eventEnd']),
                                     ('day', '2026-10-26', '2026-10-26'))
            lookup.assert_not_called()

    def test_fixed_offsets_preserve_sign_minutes_and_calendar_boundary(self):
        with patch('zoneinfo.ZoneInfo', side_effect=ZoneInfoNotFoundError) as lookup:
            for zone, expected in (('-07:00', '2026-10-25'), ('UTC-0700', '2026-10-25'),
                                   ('GMT-07', '2026-10-25'), ('+05:45', '2026-10-26'),
                                   ('+00:00', '2026-10-26'), ('-00:45', '2026-10-25')):
                with self.subTest(zone=zone):
                    period = TemporalMemory.parse('yesterday', OBSERVED, zone)
                    self.assertEqual((period['eventStart'], period['eventEnd']), (expected, expected))
            lookup.assert_not_called()

    def test_unavailable_iana_and_invalid_offsets_fail_closed(self):
        with patch('zoneinfo.ZoneInfo', side_effect=ZoneInfoNotFoundError):
            for zone in ('America/Los_Angeles', 'missing/timezone', '+24:00', '+05:60', 'UTC-99:00'):
                with self.subTest(zone=zone):
                    self.assertIsNone(TemporalMemory.parse('yesterday', OBSERVED, zone))
                    period = TemporalMemory.derive('yesterday', [{'text': 'yesterday', 'observed_at': OBSERVED}], zone)
                    self.assertEqual(period, {'text': 'yesterday', 'precision': 'unknown',
                                              'eventStart': None, 'eventEnd': None})
                    absolute = TemporalMemory.parse('2026-10-20', OBSERVED, zone)
                    self.assertEqual(absolute['eventStart'], '2026-10-20')

    def test_persisted_source_anchor_does_not_depend_on_timezone_availability(self):
        with patch('zoneinfo.ZoneInfo', side_effect=ZoneInfoNotFoundError) as lookup:
            period = TemporalMemory.parse('yesterday', OBSERVED, 'Asia/Tokyo', '2026-10-26')
            self.assertEqual((period['eventStart'], period['eventEnd']), ('2026-10-25', '2026-10-25'))
            lookup.assert_not_called()

    def test_available_iana_zone_still_controls_the_source_calendar(self):
        with patch('zoneinfo.ZoneInfo', return_value=timezone(-timedelta(hours=7))) as lookup:
            period = TemporalMemory.parse('yesterday', OBSERVED, 'America/Los_Angeles')
            self.assertEqual(period['eventStart'], '2026-10-25')
            lookup.assert_called_once_with('America/Los_Angeles')

    def test_api_accepts_fixed_offset_clock_context_and_rejects_invalid_offsets(self):
        for zone in ('-07:00', '+05:45', '+00:00'):
            with self.subTest(zone=zone):
                settings = validate_retrieval_settings({'timeZone': zone})
                self.assertEqual(settings['timeZone'], zone)
                self.assertEqual(current_time_context(zone)['timeZone'], zone)
        for zone in ('+24:00', '+05:60', '-7:00'):
            with self.subTest(zone=zone), self.assertRaises(ApiError):
                validate_retrieval_settings({'timeZone': zone})


if __name__ == '__main__':
    unittest.main()
