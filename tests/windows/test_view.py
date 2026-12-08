from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from market_energy_panel import render_energy_panel
from windows_app.core import MINUTES, ZONE
from windows_app.store import Store
from windows_app.view import make_view


DAY = '2026-11-30'
PREVIOUS = '2026-11-27'
MOMENT = datetime(2026, 11, 30, 10, 45, tzinfo=ZONE)


def record(day=DAY, **fields):
    return dict(day=day, source='unit-test', fetchedAt=day+'T10:00:00+08:00', **fields)


def local(minutes):
    return dict(day=DAY, previous=PREVIOUS, sessions=[PREVIOUS, DAY], minutes=minutes, marks=[])


class ViewTests(unittest.TestCase):
    def test_independent_strength_kept_when_amount_missing_and_codes_stay_separate(self):
        records = [record(minute='09:58', symbol='830000', kind='percent', value=1.2),
                   record(minute='09:59', symbol='800005', kind='percent', value=9.9),
                   record(minute='09:55', symbol='883421', kind='percent', value=.4)]
        view = make_view(local(records), moment=MOMENT, index_overlays=('average_price',))
        energy = view['energy']
        self.assertIsNone(energy['current_total'])
        self.assertEqual(energy['strength']['average_price']['symbol'], '830000')
        self.assertEqual(energy['strength']['points'][MINUTES.index('09:58')]['average_price_pct'], 1.2)
        self.assertIsNone(energy['strength']['points'][MINUTES.index('09:59')]['average_price_pct'])
        self.assertEqual(energy['strength']['ths_all_a']['symbol'], '883421')
        panel = render_energy_panel(energy)
        self.assertIn('class="energy-chart"', panel)
        self.assertNotIn('class="energy-line all-a-line"', panel)
        self.assertIn('class="energy-note"', panel)

    def test_newer_tdx_average_is_labelled_and_does_not_join_eastmoney_line(self):
        records = [record(minute='09:58', symbol='800005', kind='percent', value=1.2),
                   record(minute='09:59', symbol='880003', kind='percent', value=.9)]
        energy = make_view(local(records), moment=MOMENT)['energy']
        self.assertEqual(energy['strength']['average_price']['symbol'], '880003')
        self.assertIsNone(energy['strength']['points'][MINUTES.index('09:58')]['average_price_pct'])
        self.assertIn('880003（通达信备用）', render_energy_panel(energy))
        records.append(record(minute='09:59', symbol='800005', kind='percent', value=1.25))
        self.assertEqual(make_view(local(records), moment=MOMENT)['energy']['strength']['average_price']['symbol'], '800005')

    def test_same_time_comparison_and_missing_future_amounts(self):
        prior = [record(PREVIOUS, minute=minute, symbol='total', kind='amount', value=(i+1)*1e8)
                 for i, minute in enumerate(MINUTES)]
        current = [record(minute='10:30', symbol='sh000001', kind='amount', value=52e8),
                   record(minute='10:30', symbol='sz399001', kind='amount', value=70e8)]
        energy = make_view(local(prior+current), moment=MOMENT)['energy']
        self.assertEqual(energy['current_total'], 122e8)
        self.assertEqual(energy['change'], 61e8)
        self.assertEqual(energy['change_pct'], 100)
        self.assertIsNone(energy['points'][MINUTES.index('11:30')]['current'])
        self.assertIn('height="95.5" class="energy-bar-up"', render_energy_panel(energy))
        gapped = make_view(local(prior[1:]+current), moment=MOMENT)['energy']
        self.assertIsNone(gapped['change'])
        self.assertNotIn('<title>10:30 今日累计', render_energy_panel(gapped))

    def test_daily_only_dates_do_not_hide_minutes_or_skip_the_actual_prior_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'market.db')
            store.initialize()
            store.save('minutes', [record(minute='09:30', symbol='total', kind='amount', value=1e12),
                                  record('2026-11-26', minute='09:30', symbol='total', kind='amount', value=1e12)])
            store.save('financing', [record('2026-12-01', balanceYi=12345)])
            store.sessions([PREVIOUS])
            store.mark('financing', DAY, 'pending', '融资待披露')
            store.mark('minutes', '2026-12-01', 'error', '同步暂未成功')
            moment = datetime(2026, 12, 1, 10, 0, tzinfo=ZONE)
            data = store.view(moment=moment, minutes_only=True)
            view = make_view(data, moment=moment)
            self.assertEqual(view['trade_date'], DAY)
            self.assertEqual(view['phase'], '行情待更新')
            self.assertEqual(data['previous'], PREVIOUS)
            self.assertEqual(data['sessions'], ['2026-11-26', DAY])
            self.assertEqual(store.all_records()['financing'][0]['balanceYi'], 12345)
            self.assertIn('同步暂未成功', view['issues'])
            self.assertNotIn('融资待披露', view['issues'])
