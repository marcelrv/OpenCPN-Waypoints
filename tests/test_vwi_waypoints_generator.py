"""Run with: python3 -m unittest discover tests"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from vwi_waypoints_generator import DUTCH_TIME, BridgeInfo, format_operating_slot  # noqa: E402


def rule(start, end, code=None, **days):
    def instant(hhmm):
        hour, minute = map(int, hhmm.split(':'))
        return int(datetime.datetime(2000, 1, 1, hour, minute, tzinfo=DUTCH_TIME).timestamp() * 1000)
    result = {'From': instant(start), 'To': instant(end), **days}
    if code is not None:
        result['Recommendation'] = code
    return result


class OperatingSlotTest(unittest.TestCase):
    def test_plain_slot_is_unchanged(self):
        self.assertEqual(format_operating_slot(rule('09:00', '16:00')), '09:00 - 16:00')

    def test_no_service_all_day_has_no_times(self):
        for end in ('23:59', '00:00'):
            self.assertEqual(format_operating_slot(rule('00:00', end, 'GEEN')), 'Geen bediening')

    def test_no_service_part_of_day_keeps_times(self):
        self.assertEqual(format_operating_slot(rule('07:45', '10:15', 'GEEN')), '07:45 - 10:15 (Geen bediening)')

    def test_known_code_prints_label(self):
        self.assertEqual(format_operating_slot(rule('00:00', '23:59', 'VERZ')), '00:00 - 23:59 (Alleen op afroep)')

    def test_unknown_code_is_printed_as_it_is(self):
        self.assertEqual(format_operating_slot(rule('00:00', '23:59', 'XYZ')), '00:00 - 23:59 (XYZ)')

    def test_slot_without_times(self):
        self.assertEqual(format_operating_slot({'From': None, 'To': None}), 'Gesloten')
        self.assertEqual(format_operating_slot({'From': None, 'To': None, 'Recommendation': 'XYZ'}), 'XYZ')

    def test_opening_hours_text(self):
        times = [{'Id': 1, 'OperatingPeriods': [{'Start': '0105', 'End': '0331', 'OperatingRules': [
            rule('00:00', '23:59', 'GEEN', IsSunday=True)]}]}]
        self.assertIn('   Geen bediening: Zo, excl. feestdagen.',
                      BridgeInfo([], times, [], []).get_openingHours(1))


class VhfChannelsTest(unittest.TestCase):
    def test_channels_of_all_call_in_points(self):
        points = [{'ParentId': 1, 'VhfChannels': ['11']}, {'ParentId': 2, 'VhfChannels': ['20']},
                  {'ParentId': 1, 'VhfChannels': ['61', '11']}, {'ParentId': 3, 'VhfChannels': None}]
        info = BridgeInfo([], [], points, [])
        self.assertEqual(info.get_vhf_channels(1), ['11', '61'])
        self.assertEqual(info.get_vhf_channels(3), [])
        self.assertIsNone(info.get_vhf_channels(4))


if __name__ == '__main__':
    unittest.main()
