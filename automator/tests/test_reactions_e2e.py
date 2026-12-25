"""End-to-end reaction routing tests.

These drive whole events through ``lambda_handler`` / ``process_reaction`` with
``slack`` / ``groqu`` / ``call_faq_assistant`` mocked, and assert that each
reaction produces the right Slack calls — including channel-specific behaviour
(placeholders, FAQ course scope). The message-formatting layer (``util``) is
NOT mocked, so these also exercise real templating.

This replaces the old ``integration/test.py``, which fired reactions at the live
Slack API and asserted nothing.
"""

import json
import os
import sys
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch, ANY

# Load the automator lambda_function once, reusing the instance registered by
# test_automator_lambda.py if it ran first (so module-level patches target the
# same object). Bootstrap it ourselves when run in isolation.
MODNAME = 'automator_lambda_function'
if MODNAME in sys.modules:
    lambda_function = sys.modules[MODNAME]
else:
    os.environ['FAKE_DELETE'] = '1'
    src_dir = os.path.join(os.path.dirname(__file__), '..', 'src')
    os.environ['CONFIG_FILE'] = os.path.join(src_dir, 'config.yaml')
    spec = importlib.util.spec_from_file_location(
        MODNAME, os.path.join(src_dir, 'lambda_function.py')
    )
    lambda_function = importlib.util.module_from_spec(spec)
    sys.modules[MODNAME] = lambda_function
    sys.path.insert(0, src_dir)
    spec.loader.exec_module(lambda_function)
    sys.path.pop(0)


# Real channel IDs from config.yaml.
CH_DE = 'C01FABYF2RG'      # course-data-engineering
CH_ML = 'C0288NJ5XSA'      # course-ml-zoomcamp
CH_OTHER = 'C_OTHER'       # not in config -> no course / 'default' placeholder

ASKING_QUESTIONS_URL = (
    'https://datatalks.club/docs/courses/zoomcamp-logistics/asking-questions/'
)
ASKING_FOR_HELP_URL = (
    'https://datatalks.club/docs/general/guidelines/asking-for-help/'
)
AI_USAGE_GUIDELINES_URL = (
    'https://datatalks.club/docs/general/guidelines/ai-usage/'
)


def reaction_event(reaction, channel=CH_DE, ts='1700000000.000100', user='UMOD'):
    return {
        'type': 'reaction_added',
        'reaction': reaction,
        'user': user,
        'item': {'channel': channel, 'ts': ts},
    }


def deliver(event):
    """Route an event through the real top-level handler."""
    return lambda_function.lambda_handler({'event': event}, None)


class TestSlackPostRouting(unittest.TestCase):
    """Plain SLACK_POST reactions post the configured message to the thread."""

    @patch('automator_lambda_function.slack')
    def test_plain_slack_post_reactions(self, mock_slack):
        for reaction in ['dont-ask-to-ask-just-ask', 'thread']:
            with self.subTest(reaction=reaction):
                mock_slack.reset_mock()
                deliver(reaction_event(reaction))
                mock_slack.post_message_thread.assert_called_once()
                # No deletion / DM for an informational post.
                mock_slack.remove_message.assert_not_called()
                mock_slack.send_dm.assert_not_called()


class TestPlaceholderSlackPost(unittest.TestCase):
    """no-screenshot is a SLACK_POST with channel-specific link placeholders."""

    @patch('automator_lambda_function.slack')
    def test_no_screenshot_resolves_link_per_channel(self, mock_slack):
        cases = [
            (CH_DE, ASKING_QUESTIONS_URL),
            (CH_OTHER, ASKING_FOR_HELP_URL),
        ]
        for channel, expected_url in cases:
            with self.subTest(channel=channel):
                mock_slack.reset_mock()
                deliver(reaction_event('no-screenshot', channel=channel))
                mock_slack.post_message_thread.assert_called_once()
                posted = mock_slack.post_message_thread.call_args[0][1]
                self.assertIn(expected_url, posted)


class TestNoAiRouting(unittest.TestCase):
    """no-ai posts the AI usage guidelines in the thread."""

    @patch('automator_lambda_function.slack')
    def test_no_ai_posts_guidelines(self, mock_slack):
        deliver(reaction_event('no-ai'))

        mock_slack.post_message_thread.assert_called_once()
        posted = mock_slack.post_message_thread.call_args[0][1]
        self.assertIn(AI_USAGE_GUIDELINES_URL, posted)


class TestBeSpecificRouting(unittest.TestCase):
    """be-specific points course channels to course guidance and others to general guidance."""

    @patch('automator_lambda_function.slack')
    def test_be_specific_resolves_copy_per_channel(self, mock_slack):
        cases = [
            (
                CH_DE,
                ASKING_QUESTIONS_URL,
                'module, lesson, homework, or project step',
            ),
            (
                CH_OTHER,
                ASKING_FOR_HELP_URL,
                'relevant context and environment',
            ),
        ]
        for channel, expected_url, expected_context in cases:
            with self.subTest(channel=channel):
                mock_slack.reset_mock()
                deliver(reaction_event('be-specific', channel=channel))
                mock_slack.post_message_thread.assert_called_once()
                posted = mock_slack.post_message_thread.call_args[0][1]
                self.assertIn(expected_url, posted)
                self.assertIn(expected_context, posted)
                self.assertIn("it's not possible to help effectively", posted)


class TestDeleteMessageRouting(unittest.TestCase):
    """DELETE_MESSAGE reactions DM the author and (would) delete the message."""

    DELETE_REACTIONS = [
        'thread-please', 'shameless-rules', 'jobs-rules',
        'ask-in-course-channel', 'to-welcome', 'delete',
    ]

    @patch('automator_lambda_function.slack')
    def test_delete_reactions_dm_author_and_skip_delete_in_fake_mode(self, mock_slack):
        for reaction in self.DELETE_REACTIONS:
            with self.subTest(reaction=reaction):
                mock_slack.reset_mock()
                mock_slack.get_message_content.return_value = {
                    'user': 'U_AUTHOR',
                    'text': 'a message that broke a rule',
                }
                mock_slack.get_thread_replies.return_value = []

                deliver(reaction_event(reaction))

                mock_slack.send_dm.assert_called_once()
                self.assertEqual(mock_slack.send_dm.call_args[0][0], 'U_AUTHOR')
                # FAKE_DELETE=1 -> never actually deletes.
                mock_slack.remove_message.assert_not_called()

    @patch('automator_lambda_function.slack')
    def test_delete_skips_when_message_has_no_user(self, mock_slack):
        mock_slack.get_message_content.return_value = {'text': 'bot message, no user'}
        deliver(reaction_event('delete'))
        mock_slack.send_dm.assert_not_called()
        mock_slack.remove_message.assert_not_called()


class TestRepostPerChannel(unittest.TestCase):
    """REPOST_TO_THREAD_AND_DELETE reposts the original text per channel."""

    @patch('automator_lambda_function.slack')
    def test_error_log_reposts_original_message(self, mock_slack):
        cases = [
            (CH_DE, ASKING_QUESTIONS_URL),
            (CH_ML, ASKING_QUESTIONS_URL),
            (CH_OTHER, ASKING_FOR_HELP_URL),
        ]
        for channel, expected_url in cases:
            with self.subTest(channel=channel):
                mock_slack.reset_mock()
                mock_slack.get_message_content.return_value = {
                    'user': 'U_AUTHOR',
                    'text': 'here is my error log',
                }
                deliver(reaction_event('error-log-to-thread-please', channel=channel))

                mock_slack.post_message_thread.assert_called_once()
                posted = mock_slack.post_message_thread.call_args[0][1]
                self.assertIn('here is my error log', posted)
                self.assertIn(expected_url, posted)
                mock_slack.remove_message.assert_not_called()  # FAKE_DELETE


class TestFaqPerChannel(unittest.TestCase):
    """faq reaction builds a course/docs payload depending on the channel."""

    def setUp(self):
        mock = patch.object(lambda_function.website_context, 'fetch_state',
                            return_value={'schema_version': 2})
        mock.start()
        self.addCleanup(mock.stop)

    @patch('automator_lambda_function.call_faq_assistant')
    @patch('automator_lambda_function.slack')
    def test_faq_payload_scope_per_channel(self, mock_slack, mock_call):
        cases = [
            (CH_DE, 'course', 'data-engineering-zoomcamp'),
            (CH_ML, 'course', 'machine-learning-zoomcamp'),
            (CH_OTHER, 'docs', None),
        ]
        for channel, scope, course in cases:
            with self.subTest(channel=channel):
                mock_slack.reset_mock()
                mock_call.reset_mock()
                mock_slack.get_message.return_value = ('U_ASKER', 'Can I still join?')
                mock_slack.github_to_slack_markdown.side_effect = lambda text: text
                mock_call.return_value = {'answer': 'Yes, you can.'}

                deliver(reaction_event('faq', channel=channel))

                mock_call.assert_called_once()
                payload = mock_call.call_args[0][0]
                self.assertEqual(payload['question'], 'Can I still join?')
                self.assertEqual(payload['scope'], scope)
                if course is None:
                    self.assertNotIn('course', payload)
                else:
                    self.assertEqual(payload['course'], course)
                mock_slack.post_message_to_thread.assert_called_once()


class TestAskAiRouting(unittest.TestCase):
    """ask-ai reaction asks the model and posts the answer to the thread."""

    @patch('automator_lambda_function.groqu')
    @patch('automator_lambda_function.slack')
    def test_ask_ai_posts_model_answer(self, mock_slack, mock_groqu):
        mock_slack.get_message.return_value = ('U_ASKER', 'What is a vector db?')
        mock_slack.github_to_slack_markdown.side_effect = lambda text: text
        mock_groqu.ai_request.return_value = 'A vector database stores embeddings.'

        deliver(reaction_event('ask-ai'))

        mock_groqu.ai_request.assert_called_once()
        mock_slack.post_message_thread.assert_called_once()
        posted = mock_slack.post_message_thread.call_args[0][1]
        self.assertIn('A vector database stores embeddings.', posted)


class TestBanUserRouting(unittest.TestCase):
    """ban-user reaction routes to the cleanup handler and DMs the moderator."""

    @patch('automator_lambda_function.slack')
    def test_ban_user_routes_and_summarizes(self, mock_slack):
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER', 'text': 'spam',
        }
        mock_slack.get_user_info.return_value = {'name': 'spammer', 'profile': {}}
        mock_slack.search_user_messages.return_value = []
        mock_slack.get_thread_replies.return_value = []

        deliver(reaction_event('ban-user', user='UMOD'))

        mock_slack.get_message_content.assert_called_once()
        # Moderator gets the cleanup summary + an ID-only DM; spammer is not DM'd.
        mock_slack.send_dm_blocks.assert_called_once_with('UMOD', ANY, ANY)
        dm_targets = [c.args[0] for c in mock_slack.send_dm.call_args_list]
        self.assertNotIn('U_SPAMMER', dm_targets)


class TestAppMentionRouting(unittest.TestCase):
    """app_mention events route to the FAQ assistant and answer in-thread."""

    def setUp(self):
        mock = patch.object(lambda_function.website_context, 'fetch_state',
                            return_value={'schema_version': 2})
        mock.start()
        self.addCleanup(mock.stop)

    @patch('automator_lambda_function.call_faq_assistant')
    @patch('automator_lambda_function.slack')
    def test_app_mention_answers_in_thread(self, mock_slack, mock_call):
        mock_slack.github_to_slack_markdown.side_effect = lambda text: text
        mock_call.return_value = {'answer': 'Yes, you can still join.'}
        event = {
            'type': 'app_mention',
            'channel': CH_ML,
            'text': '<@UFAQBOT> Can I still join?',
            'ts': '1700000000.000100',
        }

        deliver(event)

        payload = mock_call.call_args[0][0]
        self.assertEqual(payload['scope'], 'course')
        self.assertEqual(payload['course'], 'machine-learning-zoomcamp')
        mock_slack.post_message_to_thread.assert_called_once()

    @patch('automator_lambda_function.call_faq_assistant')
    @patch('automator_lambda_function.slack')
    def test_app_mention_in_thread_answers_in_same_thread(self, mock_slack, mock_call):
        mock_slack.github_to_slack_markdown.side_effect = lambda text: text
        mock_call.return_value = {'answer': 'Yes, you can still join.'}
        event = {
            'type': 'app_mention',
            'channel': CH_ML,
            'text': '<@UFAQBOT> Can I still join?',
            'user': 'U_STUDENT',
            'ts': '1700000000.000200',
            'thread_ts': '1700000000.000100',
        }

        deliver(event)

        payload = mock_call.call_args[0][0]
        self.assertEqual(payload['scope'], 'course')
        self.assertEqual(payload['course'], 'machine-learning-zoomcamp')
        self.assertEqual(payload['question'], 'Can I still join?')
        self.assertEqual(payload['user'], 'U_STUDENT')
        mock_slack.post_message_to_thread.assert_called_once_with(
            CH_ML,
            '1700000000.000100',
            'Yes, you can still join.',
        )

    @patch('automator_lambda_function.call_faq_assistant')
    @patch('automator_lambda_function.slack')
    def test_bare_app_mention_in_thread_answers_in_same_thread(self, mock_slack, mock_call):
        mock_slack.github_to_slack_markdown.side_effect = lambda text: text
        mock_call.return_value = {'answer': 'Answer to thread question.'}
        mock_slack.get_thread_replies.return_value = [
            {
                'ts': '1700000000.000100',
                'user': 'U_STUDENT',
                'text': 'What is the homework deadline?',
            },
            {
                'ts': '1700000000.000200',
                'user': 'U_LEARNER',
                'text': '<@UFAQBOT>',
            },
        ]
        event = {
            'type': 'app_mention',
            'channel': CH_ML,
            'text': '<@UFAQBOT>',
            'user': 'U_LEARNER',
            'ts': '1700000000.000200',
            'thread_ts': '1700000000.000100',
        }

        deliver(event)

        payload = mock_call.call_args[0][0]
        self.assertEqual(payload['scope'], 'course')
        self.assertEqual(payload['course'], 'machine-learning-zoomcamp')
        self.assertEqual(payload['question'], 'What is the homework deadline?')
        self.assertEqual(payload['user'], 'U_LEARNER')
        mock_slack.post_message_to_thread.assert_called_once_with(
            CH_ML,
            '1700000000.000100',
            'Answer to thread question.',
        )

    @patch('automator_lambda_function.call_faq_assistant')
    @patch('automator_lambda_function.slack')
    def test_bare_app_mention_top_level_asks_for_question(self, mock_slack, mock_call):
        mock_slack.github_to_slack_markdown.side_effect = lambda text: text
        event = {
            'type': 'app_mention',
            'channel': CH_ML,
            'text': '<@UFAQBOT>',
            'user': 'U_LEARNER',
            'ts': '1700000000.000100',
        }

        deliver(event)

        mock_call.assert_not_called()
        mock_slack.post_message_to_thread.assert_called_once_with(
            CH_ML,
            '1700000000.000100',
            'Please include a question.',
        )


class TestSlackFaqThreadFixtures(unittest.TestCase):
    BOT_USER = 'U000000000Z'
    LAB_CHANNEL = 'C000000000A'
    REPORT_CHANNEL = 'C000000000B'

    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name('fixtures') / 'slack_faq_threads.json'
        cls.threads = json.loads(path.read_text())

    def setUp(self):
        channels = patch.dict(lambda_function.config['channels'], {
            self.LAB_CHANNEL: 'course-ml-zoomcamp',
            self.REPORT_CHANNEL: 'course-ai-mediagen',
        }, clear=True)
        channels.start()
        self.addCleanup(channels.stop)
        for target in ('slack', 'call_faq_assistant'):
            patcher = patch.object(lambda_function, target)
            setattr(self, target, patcher.start())
            self.addCleanup(patcher.stop)
        patcher = patch.object(lambda_function.website_context, 'enrich', side_effect=lambda p, *_: p)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.call_faq_assistant.return_value = {'answer': 'Fixture answer.'}
        self.slack.github_to_slack_markdown.side_effect = lambda text: text

    def send_mention(self, name, index, **overrides):
        fixture = self.threads[name]
        messages = fixture['messages']
        self.slack.get_thread_replies.return_value = messages
        event = {
            **messages[index],
            'type': 'app_mention',
            'channel': fixture['channel'],
            'thread_ts': messages[0]['ts'],
            **overrides,
        }
        lambda_function.lambda_handler({
            'event': event,
            'authorizations': [{'is_bot': True, 'user_id': self.BOT_USER}],
        }, None)

    def test_reply_nudge_uses_root_question(self):
        self.send_mention('reply_nudge', 1)
        self.assertEqual(self.call_faq_assistant.call_args.args[0]['question'],
                         self.threads['reply_nudge']['messages'][0]['text'])
        self.slack.post_message_to_thread.assert_called_once_with(
            self.LAB_CHANNEL, '2000000000.000100', 'Fixture answer.')

    def test_bare_mention_as_root_with_no_question_requests_one(self):
        self.send_mention('bare_root', 0)
        self.slack.get_thread_replies.assert_not_called()
        self.call_faq_assistant.assert_not_called()
        self.slack.post_message_to_thread.assert_called_once_with(
            self.LAB_CHANNEL, '2000000001.000100', 'Please include a question.')

    def test_bare_mention_as_reply_uses_the_question(self):
        self.send_mention('reply_nudge', 1, text=f'<@{self.BOT_USER}>')
        self.assertEqual(self.call_faq_assistant.call_args.args[0]['question'],
                         self.threads['reply_nudge']['messages'][0]['text'])
        self.slack.post_message_to_thread.assert_called_once_with(
            self.LAB_CHANNEL, '2000000000.000100', 'Fixture answer.')

    def test_draft_first_dispute_includes_root_and_previous_answer(self):
        self.send_mention('draft_disputes', 2)
        question = self.call_faq_assistant.call_args.args[0]['question']
        self.assertEqual(question, (
            'How do I turn in the first draft of my report?\n\n'
            'Previous FAQ answer: Upload the first draft through the class dashboard.\n\n'
            "Latest learner message: I can't find an upload button on the dashboard."
        ))

    def test_draft_second_dispute_refers_to_course_staff(self):
        self.send_mention('draft_disputes', 4)
        self.call_faq_assistant.assert_not_called()
        self.slack.post_message_to_thread.assert_called_once_with(
            self.REPORT_CHANNEL, '2000000002.000100',
            'I may be wrong about this. Please ask the course staff in this channel to confirm.')

    def test_mentions_outside_course_channels_are_ignored(self):
        self.send_mention('reply_nudge', 1, channel=CH_OTHER)
        self.assertEqual(self.slack.mock_calls, [])
        self.call_faq_assistant.assert_not_called()


class TestUnknownReaction(unittest.TestCase):
    """A reaction with no config does nothing."""

    @patch('automator_lambda_function.slack')
    def test_unknown_reaction_is_noop(self, mock_slack):
        deliver(reaction_event('not-a-real-reaction'))
        mock_slack.post_message_thread.assert_not_called()
        mock_slack.send_dm.assert_not_called()
        mock_slack.remove_message.assert_not_called()


if __name__ == '__main__':
    unittest.main()
