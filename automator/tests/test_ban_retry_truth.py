"""Dec 11 regression: retries of an already-completed ban must stay quiet and truthful.

Fixture IDs only; never calls real Slack, Lambda or the moderation API.
"""
import unittest
from unittest.mock import MagicMock, call, patch

from test_automator_lambda import lambda_function as app
import slack


def ban_event():
    return {'event_id': 'E_DEC11_FIXTURE', 'event': {
        'type': 'reaction_added', 'reaction': 'ban-user', 'user': 'UMOD', 'item_user': 'US',
        'item': {'channel': 'CGEN', 'ts': '100.000001'},
    }}


REAL_TEMPLATE = app.reaction_configs['ban-user']['admin_message']


class TestAbsenceProof(unittest.TestCase):
    def test_top_level_absence_is_one_bounded_read_without_pagination(self):
        # Slack answers latest=ts,limit=1 with has_more and a cursor; following
        # it walked the whole channel one message per call.
        page = {'ok': True, 'messages': [{'ts': '99.000001'}], 'has_more': True,
                'response_metadata': {'next_cursor': 'older'}}
        with patch.object(slack, '_conversations_get', return_value=page) as get:
            self.assertTrue(slack.is_message_absent('CGEN', '100.000001'))
        get.assert_called_once()
        params = get.call_args.args[1]
        self.assertEqual((params['oldest'], params['latest'], params['limit']), ('100.000001', '100.000001', 1))
        with patch.object(slack, '_conversations_get', return_value={'ok': True, 'messages': [{'ts': '100.000001'}]}):
            self.assertFalse(slack.is_message_absent('CGEN', '100.000001'))

    def test_thread_reply_absence_needs_a_successful_complete_read(self):
        pages = [{'ok': True, 'messages': [{'ts': '90'}], 'has_more': True,
                  'response_metadata': {'next_cursor': 'p2'}},
                 {'ok': True, 'messages': [{'ts': '91'}]}]
        with patch.object(slack, '_conversations_get', side_effect=pages):
            self.assertTrue(slack.is_message_absent('CGEN', '92', thread_ts='90'))
        with patch.object(slack, '_conversations_get', side_effect=pages):
            self.assertFalse(slack.is_message_absent('CGEN', '91', thread_ts='90'))
        with patch.object(slack, '_conversations_get', return_value={'ok': False, 'error': 'thread_not_found'}):
            self.assertTrue(slack.is_message_absent('CGEN', '92', thread_ts='90'))
        for bad in ({'ok': False, 'error': 'missing_scope'},
                    {'ok': True, 'messages': [{'ts': '90'}], 'has_more': True}):
            with patch.object(slack, '_conversations_get', return_value=bad):
                with self.assertRaises(RuntimeError):
                    slack.is_message_absent('CGEN', '92', thread_ts='90')

    def test_unreadable_is_not_absent(self):
        with patch.object(slack, '_conversations_get', return_value={'ok': False, 'error': 'ratelimited'}):
            with self.assertRaisesRegex(RuntimeError, 'ratelimited'):
                slack.is_message_absent('CGEN', '100.000001')


class TestAuditBoundary(unittest.TestCase):
    def test_confirmed_absent_message_skips_archive_alert_and_delete(self):
        with patch.object(slack, 'get_message_content', return_value=None), \
             patch.object(slack, 'is_message_absent', return_value=True), \
             patch.object(slack, 'alert_deletion_audit') as alert, \
             patch.object(slack.deletion_audit, 'persist') as persist, \
             patch.object(slack.requests, 'post') as post:
            with self.assertRaises(slack.MessageAlreadyAbsent):
                slack.remove_message('CGEN', '100.000001')
        alert.assert_not_called()
        persist.assert_not_called()
        post.assert_not_called()

    def test_unavailable_but_not_proven_absent_still_alerts_and_skips_delete(self):
        for absent in (False, RuntimeError('ratelimited')):
            with patch.object(slack, 'get_message_content', return_value=None), \
                 patch.object(slack, 'is_message_absent', side_effect=[absent] if isinstance(absent, Exception) else None,
                              return_value=absent), \
                 patch.object(slack, 'alert_deletion_audit') as alert, \
                 patch.object(slack.requests, 'post') as post:
                with self.assertRaisesRegex(RuntimeError, 'unavailable for audit'):
                    slack.remove_message('CGEN', '100.000001')
            alert.assert_called_once_with('AUDIT_DELETED_MESSAGE_FAILED', 'CGEN', '100.000001')
            post.assert_not_called()

    def test_fetch_failure_still_alerts(self):
        with patch.object(slack, 'get_message_content', side_effect=RuntimeError('boom')), \
             patch.object(slack, 'alert_deletion_audit') as alert, \
             patch.object(slack.requests, 'post') as post:
            with self.assertRaisesRegex(RuntimeError, 'fetch failed'):
                slack.remove_message('CGEN', '100.000001')
        alert.assert_called_once()
        post.assert_not_called()


class TestBanStatus(unittest.TestCase):
    def setUp(self):
        app._seen_event_ids.clear()
        self.addCleanup(app._seen_event_ids.clear)

    def _api(self):
        api = MagicMock()
        api.get_message_content.return_value = {'ts': '100.000001', 'user': 'US'}
        api.get_user_info.return_value = {}
        api.search_user_messages.return_value = []
        api.recent_user_messages.return_value = []
        api.get_thread_replies.return_value = []
        api.remove_message.return_value = {'ok': True}
        return api

    def _summary(self, api):
        return api.send_dm_blocks.call_args.args[1]

    def test_clean_ban_says_completed_only(self):
        api = self._api()
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            app.run(ban_event())
        summary = self._summary(api)
        self.assertIn('Ban cleanup completed', summary)
        self.assertNotIn('INCOMPLETE', summary)
        self.assertIn('*Messages deleted:* 1', summary)

    def test_connected_accounts_share_the_moderator_notice(self):
        api = self._api()
        actors = [{'user_id': 'U0INVITER01', 'roles': ['inviter', 'approver']}]
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False), \
                patch.object(app, 'ban_connections', return_value=actors) as lookup:
            app.run(ban_event())
        lookup.assert_called_once_with('CGEN', '100.000001', 'US')
        self.assertIn('Direct inviter / Human approver', self._summary(api))
        self.assertIn('https://datatalks-club.slack.com/team/U0INVITER01', self._summary(api))
        api.send_dm_blocks.assert_called_once()
        self.assertIn('Direct inviter / Human approver', api.send_dm_blocks.call_args.args[2][-1]['text']['text'])

    def test_redelivery_after_success_is_counted_as_already_removed(self):
        api = self._api()
        api.get_message_content.return_value = None
        api.remove_message.side_effect = slack.MessageAlreadyAbsent('CGEN 100.000001')
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            app.run(ban_event())  # no raise -> no further Lambda retry
        summary = self._summary(api)
        self.assertIn('Ban cleanup completed', summary)
        self.assertIn('*Messages deleted:* 0', summary)
        self.assertIn('*Already removed before this run:* 1', summary)

    def _discovery(self, api, search_error, channel_error):
        api.search_user_messages.side_effect = RuntimeError(search_error)

        def scan(user, oldest, gaps, coverage=None):
            gaps.append(f'history COTHER: {channel_error}')
            yield {'channel': {'id': 'CJOBS'}, 'ts': '101.000001'}
        api.recent_user_messages.side_effect = scan

    def test_transient_discovery_failure_keeps_bounded_retry_and_never_says_completed(self):
        api = self._api()
        self._discovery(api, 'search.messages: ratelimited', 'HTTP 503')
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            with self.assertRaisesRegex(RuntimeError, 'search: search.messages: ratelimited'):
                app.run(ban_event())
        summary = self._summary(api)
        self.assertIn('Ban cleanup INCOMPLETE — automatic retry scheduled', summary)
        self.assertNotIn('completed', summary)
        self.assertIn('*Messages deleted:* 2', summary)
        self.assertEqual(api.remove_message.call_args_list, [call('CGEN', '100.000001'), call('CJOBS', '101.000001')])
        # The bounded retry re-runs; already-removed messages are not re-counted.
        api.remove_message.side_effect = slack.MessageAlreadyAbsent('gone')
        api.search_user_messages.side_effect = None
        api.recent_user_messages.side_effect = None
        api.recent_user_messages.return_value = [{'channel': {'id': 'CJOBS'}, 'ts': '101.000001'}]
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            app.run(ban_event())
        summary = self._summary(api)
        self.assertIn('Ban cleanup completed', summary)
        self.assertIn('*Messages deleted:* 0', summary)
        self.assertIn('*Already removed before this run:* 2', summary)

    def test_permission_gaps_are_reported_without_retry_and_without_completed(self):
        api = self._api()
        self._discovery(api, 'search.messages: missing_scope', 'conversations.history: not_in_channel')
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            app.run(ban_event())  # retries cannot grant access: no retry storm
        summary = self._summary(api)
        self.assertIn('Ban cleanup INCOMPLETE — manual check needed', summary)
        self.assertNotIn('completed', summary)
        self.assertIn('history COTHER: conversations.history: not_in_channel', summary)

    def test_transient_delete_failure_retries_with_single_truthful_header(self):
        api = self._api()
        api.remove_message.return_value = {'ok': False, 'error': 'ratelimited'}
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            with self.assertRaisesRegex(RuntimeError, 'Ban cleanup incomplete'):
                app.run(ban_event())
        summary = self._summary(api)
        self.assertIn('Ban cleanup INCOMPLETE — automatic retry scheduled', summary)
        self.assertNotIn('completed', summary)

    def test_sweep_coverage_is_reported_without_downgrading_status(self):
        api = self._api()
        def sweep(user, oldest, gaps=None, coverage=None):
            coverage.update(history_channels=34, search_only_channels=171)
            return iter(())
        api.recent_user_messages.side_effect = sweep
        with patch.object(app, 'slack', api), patch.object(app, 'FAKE_DELETE', False):
            app.run(ban_event())
        summary = self._summary(api)
        self.assertIn('Ban cleanup completed', summary)
        self.assertIn('History sweep: 34 channels; 171 channels without the bot rely on search', summary)

    def test_real_template_has_one_status_header(self):
        self.assertIn('{status}', REAL_TEMPLATE)
        self.assertNotIn('Ban cleanup completed', REAL_TEMPLATE)


class TestSweepIsolation(unittest.TestCase):
    def test_one_unreadable_channel_does_not_abort_the_sweep(self):
        def get(method, params):
            if method == 'conversations.list':
                return {'ok': True, 'channels': [{'id': 'CBAD'}, {'id': 'CGOOD'}]}
            if params['channel'] == 'CBAD':
                return {'ok': False, 'error': 'not_in_channel'}
            return {'ok': True, 'messages': [{'user': 'US', 'ts': '150'}]}
        gaps = []
        with patch.object(slack, '_conversations_get', side_effect=get):
            found = list(slack.recent_user_messages('US', 100, gaps=gaps))
        self.assertEqual([(m['channel']['id'], m['ts']) for m in found], [('CGOOD', '150')])
        self.assertEqual(gaps, ['history CBAD: conversations.history: not_in_channel'])

    def test_channel_list_uses_the_token_that_has_channels_read(self):
        # Dec 11 08:15 CET: the list was pinned to the user token, which has only
        # search:read/chat:write, so every ban's sweep failed with missing_scope.
        def get(url, params=None, headers=None):
            resp = MagicMock()
            if headers['Authorization'] == 'Bearer xoxb-bot':
                resp.json.return_value = {'ok': True, 'channels': [{'id': 'CGEN', 'is_member': True}]}
            else:
                resp.json.return_value = {'ok': False, 'error': 'missing_scope'}
            return resp
        with patch.object(slack, 'SLACK_TOKEN', 'xoxb-bot'), \
                patch.object(slack, 'USER_SLACK_TOKEN', 'xoxp-user'), \
                patch.object(slack.requests, 'get', side_effect=get):
            data = slack._conversations_get('conversations.list', {'types': 'public_channel'})
        self.assertTrue(data['ok'])
        self.assertEqual(data['channels'][0]['id'], 'CGEN')

    def test_channels_without_the_bot_are_left_to_search_not_gaps(self):
        requested = []
        def get(method, params):
            if method == 'conversations.list':
                return {'ok': True, 'channels': [
                    {'id': 'CGEN', 'is_member': True}, {'id': 'COUT', 'is_member': False}]}
            requested.append(params['channel'])
            return {'ok': True, 'messages': [{'user': 'US', 'ts': '150'}]}
        gaps, coverage = [], {}
        with patch.object(slack, '_conversations_get', side_effect=get):
            found = list(slack.recent_user_messages('US', 100, gaps=gaps, coverage=coverage))
        self.assertEqual([(m['channel']['id'], m['ts']) for m in found], [('CGEN', '150')])
        self.assertEqual(requested, ['CGEN'])
        self.assertEqual(gaps, [])
        self.assertEqual(coverage, {'history_channels': 1, 'search_only_channels': 1})

    def test_short_reason_never_leaks_urls(self):
        err = RuntimeError('boom https://slack.com/api/search.messages?query=from:secret')
        self.assertEqual(slack.short_reason(err), 'boom')
        http = MagicMock(); http.response.status_code = 429
        self.assertEqual(slack.short_reason(http), 'HTTP 429')


if __name__ == '__main__':
    unittest.main()
