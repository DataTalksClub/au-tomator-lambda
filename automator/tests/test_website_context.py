import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

import requests
import yaml

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
import website_context as context
import slack

ML = 'machine-learning-zoomcamp'
MEDIA = 'production-ai-agents-generative-media'


def calendar(cohort):
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'X-WR-CALNAME:Course deadlines']
    for path, label, date in [
        ('homework/hw1', 'Homework 1', '20261211'),
        ('project/p1', 'Project 1 peer review', '20261223'),
        ('project/p1', 'Project 1 submission', '20261219'),
    ]:
        lines.extend(['BEGIN:VEVENT', 'DTSTART:' + date + 'T235959Z',
                      'SUMMARY:Course: ' + label + ' deadline',
                      'URL:https://datatalks.club/courses/' + cohort + '/' + path,
                      'DESCRIPTION:untrusted extra field', 'END:VEVENT'])
    return '\r\n'.join(lines + ['END:VCALENDAR', '']).encode()


class WebsiteContextTest(unittest.TestCase):
    def setUp(self):
        self.config = yaml.safe_load((SRC / 'config.yaml').read_text())
        self.slack = MagicMock()
        context._recent_alerts.clear()
        mock = patch.object(context.requests, 'get')
        self.get = mock.start()
        self.addCleanup(mock.stop)
        self.response = self.get.return_value.__enter__.return_value
        self.response.status_code = 200

    def test_all_channels_mapped(self):
        self.assertEqual(set(self.config['faq_assistant']['courses'].values()),
                         set(self.config['website']['courses']))

    def test_both_reported_courses_use_live_deadlines_without_credentials(self):
        for course, path in [(ML, 'ml-zoomcamp/2026'), (MEDIA, MEDIA + '/2026')]:
            payload = dict(course=course, user='U123')
            self.response.iter_content.return_value = [calendar(path)]
            state = context.enrich(payload, self.config, self.slack)['course_state']
            self.get.assert_called_with('https://datatalks.club/courses/' + path + '/calendar.ics',
                                        timeout=(2, 5), allow_redirects=False, stream=True)
            self.assertEqual(state['schema_version'], 2)
            self.assertEqual(state['course']['slug'], course)
            self.assertEqual(state['homeworks'][0]['due_date'], '2026-12-11T23:59:59+00:00')
            project, = state['projects']
            self.assertEqual(project['submission_due_date'], '2026-12-19T23:59:59+00:00')
            self.assertEqual(project['peer_review_due_date'], '2026-12-23T23:59:59+00:00')
            self.assertIsNone(project['assignments_created'])
            self.assertIsNone(project['peer_review_open'])
            self.assertNotIn('untrusted', json.dumps(state))
            self.assertNotIn('course_state', payload)
        self.slack.post_private_message.assert_not_called()

    def test_http_failure_falls_back_and_limits_admin_alerts(self):
        self.response.status_code = 503
        payload = dict(course=ML)
        for _ in range(2):
            self.assertIs(context.enrich(payload, self.config, self.slack), payload)
        self.slack.post_private_message.assert_called_once()
        self.assertIn('HTTP_503', self.slack.post_private_message.call_args.args[1])

    def test_invalid_calendar_and_timeout_fall_back(self):
        valid = calendar('ml-zoomcamp/2026')
        for body in [b'html', b'x' * 65537, calendar('ml-zoomcamp/2025'),
                     valid.replace(b'datatalks.club', b'example.com'),
                     valid.replace(b'235959Z', b'235959')]:
            self.response.iter_content.return_value = [body]
            self.assertEqual(context.enrich(dict(course=ML), self.config, self.slack), dict(course=ML))
        self.get.side_effect = requests.Timeout('sensitive detail')
        self.assertEqual(context.enrich(dict(course=ML), self.config, self.slack), dict(course=ML))
        self.assertNotIn('sensitive detail', str(self.slack.mock_calls))

    def test_global_question_skips_calendar(self):
        self.assertEqual(context.enrich({}, self.config, self.slack), {})
        self.get.assert_not_called()
        self.slack.post_private_message.assert_not_called()

    @patch('slack.requests.post')
    def test_slack_ephemeral_is_bounded_and_checks_delivery(self, post):
        post.return_value.json.return_value = {'ok': True}
        slack.post_ephemeral('C123', 'U123', '123.1', '3 assigned')
        self.assertEqual(post.call_args.args[0], 'https://slack.com/api/chat.postEphemeral')
        self.assertEqual(post.call_args.kwargs['json']['user'], 'U123')
        self.assertEqual(post.call_args.kwargs['timeout'], (2, 5))
        post.return_value.json.return_value = {'ok': False, 'error': 'user_not_in_channel'}
        with self.assertRaises(RuntimeError):
            slack.post_ephemeral('C123', 'U123', '123.1', '3 assigned')
