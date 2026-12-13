import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import main as app


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch.object(app.time, 'sleep').start()
        self.logs = patch.object(app, 'log').start()
        self.cfg = patch.dict(app.CFG, app.CFG.copy()).start()
        self.addCleanup(patch.stopall)

    def test_retry_exhaustion_raises(self):
        s = app.Session()
        response = requests.Response()
        response.status_code = 503
        s.s.request = Mock(return_value=response)
        with self.assertRaises(requests.HTTPError):
            s.get('https://example.invalid')
        self.assertEqual(s.s.request.call_count, 3)

    def test_network_failure_does_not_trigger_password_login(self):
        with patch.object(app, 'load_cache', return_value={'p': {'token': 't', 'userId': 'u'}}), \
                patch.object(app, 'get_ticket_by_token', side_effect=requests.Timeout):
            s = Mock()
            with self.assertRaises(requests.Timeout):
                app.login(s, 'p', 'password')
            s.post.assert_not_called()

    def test_unknown_balance_is_not_zero(self):
        sc = app.Sign(Mock(), 'ticket')
        sc.para = Mock(return_value={})
        self.assertIsNone(sc.coin())
        sc.para.return_value = {'totalCoin': 0}
        self.assertEqual(sc.coin(), 0)

    def test_newline_accounts_preserve_empty_password_position(self):
        app.CFG.update(phone='a\nb\nc', password='one\n\nthree')
        self.assertEqual(app.accounts(), [('a', 'one'), ('b', ''), ('c', 'three')])

    def test_all_failed_exit_code(self):
        app.CFG.update(phone='a', password='p', tasks=['sign'])
        with patch.object(app, 'run_one', return_value=False):
            self.assertEqual(app.main(), 1)

    def test_task_failure_does_not_abort_other_tasks(self):
        app.CFG['tasks'] = ['sign', 'earn', 'yunbao']
        with patch.object(app, 'login', return_value={'uid': 'x'}), \
                patch.object(app, 'Sign'), \
                patch.object(app, 'task_sign', side_effect=ValueError), \
                patch.object(app, 'task_earn', return_value=True) as earn, \
                patch.object(app, 'task_yunbao', return_value=True) as yunbao:
            self.assertFalse(app.run_one('a', 'p', 1, 1))
            earn.assert_called_once()
            yunbao.assert_called_once()

    def test_yunbao_claims_before_and_after_every_feed(self):
        app.CFG['yunbao_feed'] = 2
        events = []
        sc = Mock()
        sc.yb_info.return_value = {'userInfo': {'levelInfoMap': {'level': 2}}}
        sc.yb_claim_level.side_effect = lambda: (events.append('claim') or ([], [], [], []))
        sc.yb_food.side_effect = lambda: (events.append('feed') or {'resoultCode': '0'})
        self.assertTrue(app.task_yunbao(sc))
        self.assertEqual(events, ['claim', 'feed', 'claim', 'feed', 'claim'])

    def test_yunbao_failed_claim_prevents_level_loss(self):
        sc = Mock()
        sc.yb_info.return_value = {'userInfo': {'levelInfoMap': {'level': 2}}}
        sc.yb_claim_level.return_value = ([], [], ['failed'], [])
        self.assertFalse(app.task_yunbao(sc))
        sc.yb_food.assert_not_called()

    def test_claimed_previous_level_not_reported_as_unclaimed(self):
        app.CFG['yunbao_feed'] = 1
        sc = Mock()
        sc.yb_info.return_value = {'userInfo': {'levelInfoMap': {'level': 2}}}
        sc.yb_claim_level.side_effect = [(['V1 reward'], [], [], []),
                                       (['V2 reward'], [], [], ['V1 reward'])]
        sc.yb_food.return_value = {'resoultCode': '0'}
        self.assertTrue(app.task_yunbao(sc))
        self.assertFalse(any('过级未领' in call.args[0] for call in self.logs.call_args_list))

    def test_duplicate_prizes_keep_individual_probability(self):
        pool = [{'title': '100金豆', 'odds': 1}, {'title': '100金豆', 'odds': 3},
                {'title': '优惠券', 'odds': 6}]
        app.CFG['wheel_min_bean_rate'] = 0.5
        self.assertFalse(app._pool_judge(pool)[0])
        self.assertIn('40%', app._pool_judge(pool)[1])

    def test_promotion_is_recognized(self):
        self.assertTrue(app._pool_judge([{'title': '奖励', 'winPromotion': '话费'}])[0])

    def test_failed_lottery_is_not_counted(self):
        mc = Mock(cost=20)
        mc.wheel.return_value = [{'title': '话费', 'odds': 1}]
        mc.check.return_value = {'chanceCount': 3}
        mc.beans.return_value = 100
        mc.lottery.return_value = {'ok': False, 'msg': 'failure'}
        self.assertEqual(app.wheel_daily(mc), 0)
        self.assertEqual(mc.lottery.call_count, 1)

    def test_sign_wheel_refreshes_remaining_chances(self):
        sc = Mock()
        info = dict(ok=True, left=3, cost=20, beans=100,
                    prizes=[{'title': '100金豆', 'odds': 1}], instructions='')
        sc.sign_wheel_info.side_effect = [info, dict(info, left=0)]
        sc.sign_wheel_spin.return_value = dict(ok=True, prize='100金豆', type='3')
        self.assertEqual(app.wheel_sign(sc), 1)

    def test_atomic_cache_preserves_previous_file_on_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.json'
            path.write_text('{"old": true}', encoding='utf-8')
            with patch.object(app, 'CACHE_FILE', str(path)), \
                    patch.object(app.os, 'replace', side_effect=OSError):
                app.save_cache({'new': True})
            self.assertEqual(path.read_text(), '{"old": true}')
            self.assertEqual(len(list(Path(folder).iterdir())), 1)

    def test_earn_retries_transient_failure(self):
        sc = Mock()
        sc.tasks.return_value = [dict(state='0', taskId='a', title='访问', kind='18')]
        sc.complete.side_effect = [requests.Timeout(), {}]
        sc.coin.side_effect = [100, 105]
        self.assertTrue(app.task_earn(sc))
        self.assertEqual(sc.complete.call_count, 2)

    def test_earn_unknown_balance_does_not_invent_profit(self):
        sc = Mock()
        sc.tasks.side_effect = [[dict(state='0', taskId='a', title='访问', kind='18')], []]
        sc.coin.side_effect = [None, 105]
        self.assertTrue(app.task_earn(sc))
        self.assertIn('净变化 未知', self.logs.call_args.args[0])

    def test_sign_does_not_trigger_lottery_by_default(self):
        app.CFG['sign_lottery'] = False
        sc = Mock()
        sc.status.return_value = {'resoultCode': '0', 'data': {'isSign': 1}}
        self.assertTrue(app.task_sign(sc))
        sc.continue_days.assert_not_called()
        sc.exchange_prize.assert_not_called()

    def test_28_day_reward_does_not_claim_7_day_reward(self):
        app.CFG['sign_lottery'] = True
        sc = Mock()
        sc.status.return_value = {'resoultCode': '0', 'data': {'isSign': 1}}
        sc.continue_days.return_value = {'continueSignDays': 28}
        sc.exchange_prize.return_value = {'resoultCode': '0'}
        self.assertTrue(app.task_sign(sc))
        sc.exchange_prize.assert_called_once_with(28)

    def test_unlimited_feeding_is_not_capped_at_ten(self):
        app.CFG['yunbao_feed'] = -1
        sc = Mock()
        sc.yb_info.return_value = {'userInfo': {'levelInfoMap': {'level': 2}}}
        sc.yb_claim_level.return_value = ([], [], [], [])
        sc.yb_food.side_effect = [{'resoultCode': '0'}] * 12 + [{'resoultCode': '1', 'resoultMsg': '今日上限'}]
        self.assertTrue(app.task_yunbao(sc))
        self.assertEqual(sc.yb_food.call_count, 13)


if __name__ == '__main__':
    unittest.main()
