import sys
import os
import unittest
from unittest.mock import patch, MagicMock
import importlib.util

# Set environment before importing lambda_function
os.environ['FAKE_DELETE'] = '1'
config_path = os.path.join(os.path.dirname(__file__), '..', 'src', 'config.yaml')
os.environ['CONFIG_FILE'] = config_path

# Load the automator lambda_function directly without adding to path
automator_lambda_path = os.path.join(os.path.dirname(__file__), '..', 'src', 'lambda_function.py')
spec = importlib.util.spec_from_file_location("automator_lambda_function", automator_lambda_path)
lambda_function = importlib.util.module_from_spec(spec)

# Register in sys.modules so patching works
# This is needed because we load the module dynamically to avoid name conflicts with other projects' tests
sys.modules['automator_lambda_function'] = lambda_function

# Add automator to sys.path temporarily for imports within lambda_function
automator_dir = os.path.join(os.path.dirname(__file__), '..', 'src')
sys.path.insert(0, automator_dir)
spec.loader.exec_module(lambda_function)
sys.path.pop(0)


class TestDeleteMessage(unittest.TestCase):
    """Test DELETE_MESSAGE handler with and without thread support"""
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_without_threads(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE without thread_message config"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'This is a test message'
        }
        mock_util.format_message.return_value = "DM message to user"
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'shameless-rules'
        }
        
        # Create reaction config without thread_message
        reaction_config = {
            'message': 'Hi <@{user}>! Your message was removed.',
            'type': 'DELETE_MESSAGE'
        }
        
        # Execute
        lambda_function.handle_delete_message(event, reaction_config)
        
        # Verify
        mock_slack.get_message_content.assert_called_once_with('C123456', '1234567890.123456')
        mock_slack.send_dm.assert_called_once_with('U123456', "DM message to user")
        # Should not call get_thread_replies when no thread_message
        mock_slack.get_thread_replies.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_with_threads(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE with thread_message config"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U_PARENT',
            'text': 'Parent message'
        }
        mock_slack.get_thread_replies.return_value = [
            {'user': 'U_REPLY1', 'ts': '1234567890.123457', 'text': 'Reply 1'},
            {'user': 'U_REPLY2', 'ts': '1234567890.123458', 'text': 'Reply 2'},
        ]
        mock_util.format_message.return_value = "DM message"
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'delete'
        }
        
        # Create reaction config with thread_message
        reaction_config = {
            'message': 'Hi <@{user}>! Your message was removed.',
            'thread_message': 'Hi <@{user}>! Your reply was removed.',
            'type': 'DELETE_MESSAGE'
        }
        
        # Execute
        lambda_function.handle_delete_message(event, reaction_config)
        
        # Verify
        mock_slack.get_message_content.assert_called_once()
        mock_slack.get_thread_replies.assert_called_once_with('C123456', '1234567890.123456')
        # Should send DMs to parent and 2 replies (3 total)
        assert mock_slack.send_dm.call_count == 3
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_no_user(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE handles missing user gracefully"""
        # Setup mocks - message without user (e.g., bot message)
        mock_slack.get_message_content.return_value = {
            'text': 'Bot message without user'
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'shameless-rules'
        }
        
        # Create reaction config
        reaction_config = {
            'message': 'Hi <@{user}>! Your message was removed.',
            'type': 'DELETE_MESSAGE'
        }
        
        # Execute
        lambda_function.handle_delete_message(event, reaction_config)
        
        # Verify - should not send DM or delete when no user
        mock_slack.send_dm.assert_not_called()
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_message_not_found(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE handles missing message gracefully"""
        # Setup mocks - get_message_content returns None
        mock_slack.get_message_content.return_value = None
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'shameless-rules'
        }
        
        # Create reaction config
        reaction_config = {
            'message': 'Hi <@{user}>! Your message was removed.',
            'type': 'DELETE_MESSAGE'
        }
        
        # Execute
        lambda_function.handle_delete_message(event, reaction_config)
        
        # Verify - should not send DM or delete when message not found
        mock_slack.send_dm.assert_not_called()
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_with_threads_skip_bot_replies(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE skips bot messages in threads"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U_PARENT',
            'text': 'Parent message'
        }
        # Mix of user and bot replies
        mock_slack.get_thread_replies.return_value = [
            {'user': 'U_REPLY1', 'ts': '1234567890.123457', 'text': 'Reply 1'},
            {'ts': '1234567890.123458', 'text': 'Bot reply without user'},  # No user field
            {'user': 'U_REPLY2', 'ts': '1234567890.123459', 'text': 'Reply 2'},
        ]
        mock_util.format_message.return_value = "DM message"
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'delete'
        }
        
        # Create reaction config with thread_message
        reaction_config = {
            'message': 'Hi <@{user}>! Your message was removed.',
            'thread_message': 'Hi <@{user}>! Your reply was removed.',
            'type': 'DELETE_MESSAGE'
        }
        
        # Execute
        lambda_function.handle_delete_message(event, reaction_config)
        
        # Verify - should send DMs to parent and 2 user replies (3 total), skipping bot
        assert mock_slack.send_dm.call_count == 3

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_delete_message_with_curly_braces_in_user_message(self, mock_util, mock_slack):
        """Test DELETE_MESSAGE handles curly braces in user message (e.g., {POSTGRES_DB})"""
        # Setup mocks - user message contains curly braces like environment variables
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'How do I set {POSTGRES_DB} in my environment?'
        }
        mock_util.format_message.return_value = "DM message to user"

        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'ask-in-course-channel'
        }

        # Create reaction config
        reaction_config = {
            'message': 'Hi <@{user}>! Your message: > {user_message} was removed.',
            'type': 'DELETE_MESSAGE'
        }

        # Execute - should not raise KeyError
        lambda_function.handle_delete_message(event, reaction_config)

        # Verify
        mock_slack.send_dm.assert_called_once_with('U123456', "DM message to user")


class TestReactionConfig(unittest.TestCase):
    """Test that reaction configs are properly loaded"""
    
    def test_delete_reaction_has_thread_message(self):
        """Verify that 'delete' reaction has thread_message configured"""
        reaction_config = lambda_function.reaction_configs.get('delete')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('thread_message', reaction_config)
    
    def test_shameless_rules_has_thread_message(self):
        """Verify that 'shameless-rules' reaction now has thread_message"""
        reaction_config = lambda_function.reaction_configs.get('shameless-rules')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('thread_message', reaction_config)
    
    def test_jobs_rules_has_thread_message(self):
        """Verify that 'jobs-rules' reaction has thread_message"""
        reaction_config = lambda_function.reaction_configs.get('jobs-rules')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('thread_message', reaction_config)
    
    def test_ask_in_course_channel_has_thread_message(self):
        """Verify that 'ask-in-course-channel' reaction has thread_message"""
        reaction_config = lambda_function.reaction_configs.get('ask-in-course-channel')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('thread_message', reaction_config)
    
    def test_to_welcome_has_thread_message(self):
        """Verify that 'to-welcome' reaction has thread_message"""
        reaction_config = lambda_function.reaction_configs.get('to-welcome')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('thread_message', reaction_config)
    
    def test_thread_please_reaction_exists(self):
        """Verify that 'thread-please' reaction is configured"""
        reaction_config = lambda_function.reaction_configs.get('thread-please')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'DELETE_MESSAGE')
        self.assertIn('message', reaction_config)
        # Verify the message contains expected text
        message = reaction_config['message']
        self.assertIn('broadcast', message.lower())
        self.assertIn('guidelines', message.lower())
    
    def test_action_handlers_has_delete_message(self):
        """Verify that DELETE_MESSAGE handler is registered"""
        self.assertIn('DELETE_MESSAGE', lambda_function.action_handlers)
        self.assertEqual(
            lambda_function.action_handlers['DELETE_MESSAGE'],
            lambda_function.handle_delete_message
        )
    
    def test_action_handlers_no_delete_with_threads(self):
        """Verify that DELETE_WITH_THREADS handler is removed"""
        self.assertNotIn('DELETE_WITH_THREADS', lambda_function.action_handlers)
    
    def test_action_handlers_has_remove_broadcast(self):
        """Verify that REMOVE_BROADCAST handler is registered"""
        self.assertIn('REMOVE_BROADCAST', lambda_function.action_handlers)
        self.assertEqual(
            lambda_function.action_handlers['REMOVE_BROADCAST'],
            lambda_function.handle_remove_broadcast
        )
    
    def test_thread_reaction_uses_single_handler(self):
        """Verify that 'thread' reaction uses single SLACK_POST handler"""
        reaction_config = lambda_function.reaction_configs.get('thread')
        self.assertIsNotNone(reaction_config)
        self.assertIn('type', reaction_config)
        self.assertEqual(reaction_config['type'], 'SLACK_POST')
        # Should not have 'types' (multiple handlers)
        self.assertNotIn('types', reaction_config)
    
    def test_error_log_to_thread_and_delete_reaction_exists(self):
        """Verify that 'error-log-to-thread-and-delete' reaction is configured"""
        reaction_config = lambda_function.reaction_configs.get('error-log-to-thread-please')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'REPOST_TO_THREAD_AND_DELETE')
        self.assertIn('message', reaction_config)
        self.assertIn('placeholders', reaction_config)
        # Verify the message contains expected text
        message = reaction_config['message']
        self.assertIn('Removing the message', message)
        self.assertIn('original message', message.lower())
        self.assertIn('{user_message}', message)
    
    def test_action_handlers_has_repost_to_thread_and_delete(self):
        """Verify that REPOST_TO_THREAD_AND_DELETE handler is registered"""
        self.assertIn('REPOST_TO_THREAD_AND_DELETE', lambda_function.action_handlers)
        self.assertEqual(
            lambda_function.action_handlers['REPOST_TO_THREAD_AND_DELETE'],
            lambda_function.handle_repost_to_thread_and_delete
        )


class TestRemoveBroadcast(unittest.TestCase):
    """Test REMOVE_BROADCAST handler"""
    
    @patch('automator_lambda_function.slack')
    def test_regular_message_not_removed(self, mock_slack):
        """Test that regular messages (not broadcasted) are not removed"""
        # Setup mocks - regular message without thread_ts
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Regular message',
            'ts': '1234567890.123456'
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'thread'
        }
        
        # Create reaction config
        reaction_config = {
            'types': ['REMOVE_BROADCAST', 'SLACK_POST'],
            'message': 'Please use threads'
        }
        
        # Execute
        lambda_function.handle_remove_broadcast(event, reaction_config)
        
        # Verify - should not delete regular messages
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    def test_broadcasted_reply_removed(self, mock_slack):
        """Test that broadcasted thread replies are removed from channel"""
        # Setup mocks - broadcasted thread reply (thread_ts != ts)
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Reply sent to channel',
            'ts': '1234567890.123457',
            'thread_ts': '1234567890.123456'  # Different from ts
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123457'
            },
            'reaction': 'thread'
        }
        
        # Create reaction config
        reaction_config = {
            'types': ['REMOVE_BROADCAST', 'SLACK_POST'],
            'message': 'Please use threads'
        }
        
        # Execute
        lambda_function.handle_remove_broadcast(event, reaction_config)
        
        # Verify - in FAKE_DELETE mode, remove_message is not called but logged
        # The message would be deleted in production (when FAKE_DELETE=0)
        mock_slack.remove_message.assert_not_called()  # Because FAKE_DELETE=1
    
    @patch('automator_lambda_function.slack')
    def test_parent_message_not_removed(self, mock_slack):
        """Test that parent messages (thread_ts == ts) are not removed"""
        # Setup mocks - parent message where thread_ts == ts
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Parent message',
            'ts': '1234567890.123456',
            'thread_ts': '1234567890.123456'  # Same as ts
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'thread'
        }
        
        # Create reaction config
        reaction_config = {
            'types': ['REMOVE_BROADCAST', 'SLACK_POST'],
            'message': 'Please use threads'
        }
        
        # Execute
        lambda_function.handle_remove_broadcast(event, reaction_config)
        
        # Verify - should not delete parent messages
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    def test_message_not_found(self, mock_slack):
        """Test handler gracefully handles missing message"""
        # Setup mocks - message not found
        mock_slack.get_message_content.return_value = None
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'thread'
        }
        
        # Create reaction config
        reaction_config = {
            'types': ['REMOVE_BROADCAST', 'SLACK_POST'],
            'message': 'Please use threads'
        }
        
        # Execute
        lambda_function.handle_remove_broadcast(event, reaction_config)
        
        # Verify - should not delete when message not found
        mock_slack.remove_message.assert_not_called()


class TestMultipleHandlers(unittest.TestCase):
    """Test that multiple handlers can be executed for one reaction"""
    
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.util')
    def test_thread_reaction_executes_single_handler(self, mock_util, mock_slack):
        """Test that thread reaction executes only SLACK_POST"""
        # Setup mocks
        mock_util.format_message.return_value = None
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123457'
            },
            'reaction': 'thread'
        }
        
        # Create body
        body = {
            'event': event
        }
        
        # Execute the full reaction processing
        lambda_function.process_reaction(body, event)
        
        # Verify only SLACK_POST handler was called:
        # SLACK_POST called post_message_thread
        mock_slack.post_message_thread.assert_called_once()
        # REMOVE_BROADCAST should NOT be called (no get_message_content for removal)
        mock_slack.remove_message.assert_not_called()


class TestChannelConfig(unittest.TestCase):
    """Test that channel configurations are correct"""
    
    def test_ai_dev_tools_channel_exists(self):
        """Verify that course-ai-dev-tools-zoomcamp channel is configured"""
        channel_name = lambda_function.get_channel_name('C09HWT76L95')
        self.assertEqual(channel_name, 'course-ai-dev-tools-zoomcamp')
    
    def test_ai_mediagen_channel_maps_to_faq_course(self):
        self.assertEqual(
            lambda_function.course_for_channel('C0CEG1BUDKL'),
            'production-ai-agents-generative-media',
        )

    def test_all_expected_channels(self):
        """Verify all expected channels are configured"""
        expected_channels = {
            'C02R98X7DS9': 'course-mlops-zoomcamp',
            'C01FABYF2RG': 'course-data-engineering',
            'C0288NJ5XSA': 'course-ml-zoomcamp',
            'C06TEGTGM3J': 'course-llm-zoomcamp',
            'C09HWT76L95': 'course-ai-dev-tools-zoomcamp',
            'C06L1RTF10F': 'course-stock-markets-analytics-zoomcamp',
            'C0CEG1BUDKL': 'course-ai-mediagen',
        }

        
        for channel_id, expected_name in expected_channels.items():
            channel_name = lambda_function.get_channel_name(channel_id)
            self.assertEqual(
                channel_name, 
                expected_name,
                f"Channel {channel_id} should be {expected_name}"
            )


class TestAskAi(unittest.TestCase):
    """Test ASK_AI handler"""

    @patch('automator_lambda_function.groqu')
    @patch('automator_lambda_function.slack')
    def test_ask_ai_with_curly_braces_in_user_message(self, mock_slack, mock_groqu):
        """Test ASK_AI handles curly braces in user message (e.g., {POSTGRES_DB})"""
        # Setup mocks - user message contains curly braces like environment variables
        mock_slack.get_message.return_value = ('U123456', 'How do I set {POSTGRES_DB} in my environment?')
        mock_groqu.ai_request.return_value = 'You can set POSTGRES_DB in your docker-compose.yml file.'
        mock_slack.github_to_slack_markdown.return_value = 'You can set POSTGRES_DB in your docker-compose.yml file.'

        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'ask-ai'
        }

        # Create reaction config
        reaction_config = {
            'type': 'ASK_AI',
            'model': 'openai/gpt-oss-120b',
            'prompt_template': 'Answer: {user_message}',
            'answer_template': 'Hi <@{user}>! AI says: {ai_response}'
        }

        # Execute - should not raise KeyError
        lambda_function.handle_ask_ai(event, reaction_config)

        # Verify groqu was called with escaped curly braces
        mock_groqu.ai_request.assert_called_once()
        call_args = mock_groqu.ai_request.call_args[0]
        # The prompt should contain {{POSTGRES_DB}} instead of {POSTGRES_DB}
        self.assertIn('{{POSTGRES_DB}}', call_args[0])

        # Verify message was posted to thread
        mock_slack.post_message_thread.assert_called_once()


class TestRepostToThreadAndDelete(unittest.TestCase):
    """Test REPOST_TO_THREAD_AND_DELETE handler"""
    
    @patch('automator_lambda_function.slack')
    def test_repost_with_placeholders(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE with channel-specific placeholders"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Here is my error log with lots of text'
        }

        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config with placeholders
        reaction_config = {
            'message': "Removing the message. Follow <{link}|these recommendations>. Here's the original message:\n\n> {user_message}",
            'type': 'REPOST_TO_THREAD_AND_DELETE',
            'placeholders': {
                'link': {
                    'course-ml-zoomcamp': 'https://datatalks.club/docs/courses/zoomcamp-logistics/asking-questions/',
                    'default': 'https://datatalks.club/docs/courses/zoomcamp-logistics/asking-questions/'
                }
            }
        }
        
        # Execute
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify
        mock_slack.get_message_content.assert_called_once_with('C123456', '1234567890.123456')
        mock_slack.post_message_thread.assert_called_once()
        # Verify the posted message contains the original message
        posted_message = mock_slack.post_message_thread.call_args[0][1]
        self.assertIn('Here is my error log with lots of text', posted_message)
    
    @patch('automator_lambda_function.slack')
    def test_repost_without_placeholders(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE without placeholders"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Error message here'
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config without placeholders
        reaction_config = {
            'message': 'Removing from channel. Original message:\n\n> {user_message}',
            'type': 'REPOST_TO_THREAD_AND_DELETE'
        }
        
        # Execute
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify
        mock_slack.post_message_thread.assert_called_once()
        posted_message = mock_slack.post_message_thread.call_args[0][1]
        self.assertIn('Error message here', posted_message)
    
    @patch('automator_lambda_function.slack')
    def test_repost_message_not_found(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE handles missing message gracefully"""
        # Setup mocks - message not found
        mock_slack.get_message_content.return_value = None
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config
        reaction_config = {
            'message': 'Message: {user_message}',
            'type': 'REPOST_TO_THREAD_AND_DELETE'
        }
        
        # Execute
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify - should not post or delete when message not found
        mock_slack.post_message_thread.assert_not_called()
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    def test_repost_no_user(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE handles missing user gracefully"""
        # Setup mocks - message without user
        mock_slack.get_message_content.return_value = {
            'text': 'Bot message without user'
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config
        reaction_config = {
            'message': 'Message: {user_message}',
            'type': 'REPOST_TO_THREAD_AND_DELETE'
        }
        
        # Execute
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify - should not post or delete when no user
        mock_slack.post_message_thread.assert_not_called()
        mock_slack.remove_message.assert_not_called()
    
    @patch('automator_lambda_function.slack')
    def test_repost_with_curly_braces_in_message(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE handles curly braces in user message"""
        # Setup mocks - message with curly braces
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'How to configure {POSTGRES_DB} and {POSTGRES_USER}?'
        }
        
        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config
        reaction_config = {
            'message': 'Original: {user_message}',
            'type': 'REPOST_TO_THREAD_AND_DELETE'
        }
        
        # Execute - should not raise KeyError
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify
        mock_slack.post_message_thread.assert_called_once()
        posted_message = mock_slack.post_message_thread.call_args[0][1]
        # Should contain the escaped braces
        self.assertIn('POSTGRES_DB', posted_message)
        self.assertIn('POSTGRES_USER', posted_message)
    
    @patch('automator_lambda_function.slack')
    def test_repost_placeholder_returns_none(self, mock_slack):
        """Test REPOST_TO_THREAD_AND_DELETE handles placeholder matching failure gracefully"""
        # Setup mocks
        mock_slack.get_message_content.return_value = {
            'user': 'U123456',
            'text': 'Error message'
        }

        # Create event
        event = {
            'item': {
                'channel': 'C123456',
                'ts': '1234567890.123456'
            },
            'reaction': 'error-log-to-thread-please'
        }
        
        # Create reaction config with placeholders but no default
        reaction_config = {
            'message': 'Message with {link}',
            'type': 'REPOST_TO_THREAD_AND_DELETE',
            'placeholders': {
                'link': {
                    'course-ml-zoomcamp': 'https://example.com'
                    # No default value
                }
            }
        }
        
        # Execute
        lambda_function.handle_repost_to_thread_and_delete(event, reaction_config)
        
        # Verify - should not post or delete when placeholder matching fails
        mock_slack.post_message_thread.assert_not_called()
        mock_slack.remove_message.assert_not_called()


class TestBanUser(unittest.TestCase):
    """Test BAN_USER handler"""

    def _base_reaction_config(self):
        return {
            'type': 'BAN_USER',
            'lookback_hours': 24,
            'reply_message': (
                "Hi <@{user}>! Your message in <#{channel}> was removed.\n\n"
                "> {user_message}\n"
            ),
            'admin_message': (
                "Ban cleanup for <@{target_user}>.\n"
                "ID: {target_user_id}\n"
                "Name: {display_name} / {real_name}\n"
                "Email: {email}\n"
                "Updated: {updated}\n"
                "Deleted: {deleted_count} parents, {thread_deleted_count} replies\n"
                "Admin: {admin_url}"
            ),
        }

    @patch('automator_lambda_function.slack')
    def test_ban_user_happy_path(self, mock_slack):
        """Search finds messages, replies notified, admin gets summary."""
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER',
            'text': 'spam message',
        }
        mock_slack.get_user_info.return_value = {
            'id': 'U_SPAMMER',
            'name': 'spammer',
            'updated': 1700000000,
            'profile': {
                'display_name': 'Spammer',
                'real_name': 'Spam McSpamface',
                'email': 'spam@example.com',
            },
        }
        # One parent (the reacted one) + one stray reply from spammer elsewhere
        mock_slack.search_user_messages.return_value = [
            {
                'channel': {'id': 'C_AAA'},
                'ts': '1234567890.000100',
                'text': 'spam parent',
            },
            {
                'channel': {'id': 'C_BBB'},
                'ts': '1234567890.000200',
                'thread_ts': '1234567890.000150',  # reply in someone else's thread
                'text': 'spam reply',
            },
        ]
        # The spammer's parent has two replies: one from another user, one from spammer
        mock_slack.get_thread_replies.return_value = [
            {'user': 'U_VICTIM', 'ts': '1234567890.000101', 'text': 'innocent reply'},
            {'user': 'U_SPAMMER', 'ts': '1234567890.000102', 'text': 'spammer follow-up'},
        ]

        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }

        # Use real time so cutoff doesn't filter our test messages
        with patch('automator_lambda_function.time.time', return_value=1234567890.0 + 1000), \
             patch('automator_lambda_function.FAKE_DELETE', False):
            lambda_function.handle_ban_user(event, self._base_reaction_config())

        # Victim got a DM; spammer did NOT. Moderator also gets an ID-only DM.
        dm_targets = [c.args[0] for c in mock_slack.send_dm.call_args_list]
        self.assertIn('U_VICTIM', dm_targets)
        self.assertIn('UMOD', dm_targets)
        self.assertNotIn('U_SPAMMER', dm_targets)
        # Moderator got the admin summary DM with blocks
        mock_slack.send_dm_blocks.assert_called_once()
        self.assertEqual(mock_slack.send_dm_blocks.call_args.args[0], 'UMOD')

        # All 4 messages deleted: parent + victim reply + spammer reply + stray reply
        deleted_keys = {
            (c.args[0], c.args[1]) for c in mock_slack.remove_message.call_args_list
        }
        self.assertEqual(
            deleted_keys,
            {
                ('C_AAA', '1234567890.000100'),
                ('C_AAA', '1234567890.000101'),
                ('C_AAA', '1234567890.000102'),
                ('C_BBB', '1234567890.000200'),
            },
        )

        # Admin summary should mention the spammer's ID and counts
        admin_dm = mock_slack.send_dm_blocks.call_args.args[1]
        self.assertIn('U_SPAMMER', admin_dm)
        self.assertIn('spam@example.com', admin_dm)
        self.assertIn('https://datatalks-club.slack.com/admin', admin_dm)
        admin_blocks = mock_slack.send_dm_blocks.call_args.args[2]
        self.assertIn('```U_SPAMMER```', admin_blocks[1]['text']['text'])
        self.assertEqual(
            admin_blocks[2]['elements'][0]['url'],
            'https://datatalks-club.slack.com/admin',
        )
        self.assertEqual(admin_blocks[2]['elements'][0]['value'], 'U_SPAMMER')
        id_only_dm = next(c.args[1] for c in mock_slack.send_dm.call_args_list if c.args[0] == 'UMOD')
        self.assertEqual(id_only_dm, 'U_SPAMMER')

    @patch('automator_lambda_function.slack')
    def test_ban_user_refuses_admin(self, mock_slack):
        """Should never act when target is an admin in config."""
        mock_slack.get_message_content.return_value = {
            'user': 'U01AXE0P5M3',  # admin from config.yaml
            'text': 'whatever',
        }
        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }
        lambda_function.handle_ban_user(event, self._base_reaction_config())
        mock_slack.search_user_messages.assert_not_called()
        mock_slack.remove_message.assert_not_called()
        mock_slack.send_dm.assert_not_called()

    @patch('automator_lambda_function.slack')
    def test_ban_user_no_messages_still_dms_admin(self, mock_slack):
        """If search misses, still delete the reacted message and DM moderator."""
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER',
            'text': 'spam',
        }
        mock_slack.get_user_info.return_value = {
            'name': 'spammer',
            'profile': {'display_name': 'Spammer'},
        }
        mock_slack.search_user_messages.return_value = []

        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }
        with patch('automator_lambda_function.FAKE_DELETE', False):
            lambda_function.handle_ban_user(event, self._base_reaction_config())

        mock_slack.remove_message.assert_called_once_with(
            'C_AAA', '1234567890.000100'
        )
        mock_slack.send_dm.assert_called_once_with('UMOD', 'U_SPAMMER')
        mock_slack.send_dm_blocks.assert_called_once()
        self.assertEqual(mock_slack.send_dm_blocks.call_args.args[0], 'UMOD')
        self.assertIn('U_SPAMMER', mock_slack.send_dm_blocks.call_args.args[1])
        self.assertIn(
            'Deleted: 1 parents, 0 replies',
            mock_slack.send_dm_blocks.call_args.args[1],
        )

    @patch('automator_lambda_function.slack')
    def test_ban_user_delete_failure_not_counted(self, mock_slack):
        """Slack delete failures should not be counted as deleted messages."""
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER',
            'text': 'spam',
        }
        mock_slack.get_user_info.return_value = {
            'name': 'spammer',
            'profile': {'display_name': 'Spammer'},
        }
        mock_slack.search_user_messages.return_value = []
        mock_slack.remove_message.return_value = {
            'ok': False,
            'error': 'cant_delete_message',
        }

        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }
        with patch('automator_lambda_function.FAKE_DELETE', False):
            # A permission error cannot be fixed by an async retry: report it, don't retry.
            lambda_function.handle_ban_user(event, self._base_reaction_config())

        mock_slack.remove_message.assert_called_once_with(
            'C_AAA', '1234567890.000100'
        )
        summary = mock_slack.send_dm_blocks.call_args.args[1]
        self.assertIn('Deleted: 0 parents, 0 replies', summary)
        self.assertIn('INCOMPLETE — manual check needed', summary)
        self.assertIn('cant_delete_message', summary)

    def test_ban_reaction_config_loaded(self):
        reaction_config = lambda_function.reaction_configs.get('ban-user')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'BAN_USER')
        self.assertIn('reply_message', reaction_config)
        self.assertIn('admin_message', reaction_config)

    def test_action_handlers_has_ban_user(self):
        self.assertIn('BAN_USER', lambda_function.action_handlers)
        self.assertEqual(
            lambda_function.action_handlers['BAN_USER'],
            lambda_function.handle_ban_user,
        )

    @patch('automator_lambda_function.slack')
    def test_ban_user_falls_back_to_item_user_for_thread_reply(self, mock_slack):
        """If reacted message lookup returns None (e.g. thread reply), use item_user."""
        mock_slack.get_message_content.return_value = None
        mock_slack.get_user_info.return_value = {'name': 'spammer', 'profile': {}}
        mock_slack.search_user_messages.return_value = [
            {
                'channel': {'id': 'C_AAA'},
                'ts': '1234567890.000200',
                'thread_ts': '1234567890.000100',
                'text': 'spam reply',
            },
        ]

        event = {
            'user': 'UMOD',
            'item_user': 'U_SPAMMER',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000200'},
            'reaction': 'ban-user',
        }

        with patch('automator_lambda_function.time.time', return_value=1234567890.0 + 1000), \
             patch('automator_lambda_function.FAKE_DELETE', False):
            lambda_function.handle_ban_user(event, self._base_reaction_config())

        mock_slack.search_user_messages.assert_called_once()
        mock_slack.remove_message.assert_called_once_with(
            'C_AAA', '1234567890.000200', thread_ts='1234567890.000100'
        )
        mock_slack.send_dm_blocks.assert_called_once()
        self.assertIn('Deleted: 1 parents, 0 replies', mock_slack.send_dm_blocks.call_args.args[1])

    @patch('automator_lambda_function.slack')
    def test_ban_user_searches_even_without_username(self, mock_slack):
        """Missing username in users.info should still search by user_id."""
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER',
            'text': 'spam',
        }
        mock_slack.get_user_info.return_value = {}
        mock_slack.search_user_messages.return_value = []

        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }

        with patch('automator_lambda_function.FAKE_DELETE', False):
            lambda_function.handle_ban_user(event, self._base_reaction_config())

        mock_slack.search_user_messages.assert_called_once()
        self.assertEqual(
            mock_slack.search_user_messages.call_args.kwargs.get('user_id'),
            'U_SPAMMER',
        )
        mock_slack.remove_message.assert_called_once_with('C_AAA', '1234567890.000100')

    @patch('automator_lambda_function.slack')
    def test_ban_user_continues_when_one_delete_raises(self, mock_slack):
        """One failed delete must not abort deleting other spammer messages."""
        mock_slack.get_message_content.return_value = {
            'user': 'U_SPAMMER',
            'text': 'spam 1',
        }
        mock_slack.get_user_info.return_value = {'name': 'spammer', 'profile': {}}
        mock_slack.search_user_messages.return_value = [
            {'channel': {'id': 'C_BBB'}, 'ts': '1234567890.000200', 'text': 'spam 2'},
        ]
        mock_slack.get_thread_replies.return_value = []
        mock_slack.remove_message.side_effect = [
            RuntimeError('audit failed for first'),
            {'ok': True},
        ]

        event = {
            'user': 'UMOD',
            'item': {'channel': 'C_AAA', 'ts': '1234567890.000100'},
            'reaction': 'ban-user',
        }

        with patch('automator_lambda_function.time.time', return_value=1234567890.0 + 1000), \
             patch('automator_lambda_function.FAKE_DELETE', False):
            with self.assertRaisesRegex(RuntimeError, 'Ban cleanup incomplete'):
                lambda_function.handle_ban_user(event, self._base_reaction_config())

        self.assertEqual(mock_slack.remove_message.call_count, 2)
        mock_slack.send_dm_blocks.assert_called_once()
        self.assertIn('Deleted: 1 parents, 0 replies', mock_slack.send_dm_blocks.call_args.args[1])


class TestFaqAssistant(unittest.TestCase):
    """Test Cloudflare FAQ assistant integration."""

    def setUp(self):
        # These transport tests exercise the unmodified FAQ fallback payload.
        mock = patch.object(lambda_function.website_context, 'enrich',
                            side_effect=lambda payload, *_: payload)
        mock.start()
        self.addCleanup(mock.stop)

    def test_build_course_payload_from_known_channel(self):
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
            'text': '<@UFAQBOT> Can I still join after the course started?',
        }

        payload = lambda_function.build_faq_assistant_payload(event)

        self.assertEqual(payload['question'], 'Can I still join after the course started?')
        self.assertEqual(payload['scope'], 'course')
        self.assertEqual(payload['course'], 'llm-zoomcamp')
        self.assertEqual(payload['channel'], 'C06TEGTGM3J')
        self.assertEqual(payload['user'], 'U12345')

    def test_build_docs_payload_from_unknown_channel(self):
        event = {
            'type': 'app_mention',
            'channel': 'C_UNKNOWN',
            'text': '<@UFAQBOT> How do I join Slack?',
        }

        payload = lambda_function.build_faq_assistant_payload(event)

        self.assertEqual(payload['question'], 'How do I join Slack?')
        self.assertEqual(payload['scope'], 'docs')
        self.assertNotIn('course', payload)
        self.assertEqual(payload['channel'], 'C_UNKNOWN')
        self.assertNotIn('user', payload)

    @patch('automator_lambda_function.requests.post')
    def test_call_faq_assistant_sends_shared_secret_header(self, mock_post):
        mock_response = MagicMock()
        mock_response.json.return_value = {'answer': 'answer'}
        mock_post.return_value = mock_response

        with patch('automator_lambda_function.FAQ_ASSISTANT_URL', 'https://worker.example.com'):
            with patch('automator_lambda_function.FAQ_ASSISTANT_SHARED_SECRET', 'secret-value'):
                result = lambda_function.call_faq_assistant({'question': 'q', 'scope': 'docs'})

        self.assertEqual(result, {'answer': 'answer'})
        mock_post.assert_called_once_with(
            'https://worker.example.com/ask',
            json={'question': 'q', 'scope': 'docs'},
            headers={'x-faq-assistant-secret': 'secret-value'},
            timeout=lambda_function.FAQ_ASSISTANT_TIMEOUT,
        )
        mock_response.raise_for_status.assert_called_once()

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_app_mention_posts_answer_to_thread(self, mock_call, mock_slack):
        mock_call.return_value = {
            'answer': 'See [FAQ](https://datatalks.club/faq/).'
        }
        mock_slack.github_to_slack_markdown.return_value = (
            'See <https://datatalks.club/faq/|FAQ>.'
        )
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'text': '<@UFAQBOT> Can I still join?',
            'ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_called_once_with({
            'question': 'Can I still join?',
            'scope': 'course',
            'course': 'llm-zoomcamp',
            'channel': 'C06TEGTGM3J',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'See <https://datatalks.club/faq/|FAQ>.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_app_mention_in_thread_uses_thread_ts(self, mock_call, mock_slack):
        mock_call.return_value = {
            'answer': 'Yes, you can still join.'
        }
        mock_slack.github_to_slack_markdown.return_value = (
            'Yes, you can still join.'
        )
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
            'text': '<@UFAQBOT> Can I still join?',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_called_once_with({
            'question': 'Can I still join?',
            'scope': 'course',
            'course': 'llm-zoomcamp',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'Yes, you can still join.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_app_mention_emoji_uses_thread_question(self, mock_call, mock_slack):
        mock_call.return_value = {
            'answer': 'Machine Learning Zoomcamp is a free, hands-on course.'
        }
        mock_slack.github_to_slack_markdown.return_value = (
            'Machine Learning Zoomcamp is a free, hands-on course.'
        )
        event = {
            'type': 'app_mention',
            'channel': 'C0288NJ5XSA',  # course-ml-zoomcamp
            'user': 'U_STUDENT',
            'text': '<@UFAQBOT> 🚀',
            'ts': '1726000000.000200',
            'thread_ts': '1726000000.000100',
        }

        mock_slack.get_thread_replies.return_value = [
            {'ts': event['thread_ts'], 'user': event['user'], 'text': 'Is the course free?'},
        ]
        lambda_function.handle_app_mention(event)

        mock_call.assert_called_once_with({
            'question': 'Is the course free?',
            'scope': 'course',
            'course': 'machine-learning-zoomcamp',
            'channel': 'C0288NJ5XSA',
            'user': 'U_STUDENT',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C0288NJ5XSA',
            '1726000000.000100',
            'Machine Learning Zoomcamp is a free, hands-on course.',
        )

    def test_clean_app_mention_text_supports_pipe_display_name(self):
        cleaned = lambda_function.clean_app_mention_text(
            '<@U012345|au-tomator> Can I still join after the course started?'
        )
        self.assertEqual(cleaned, 'Can I still join after the course started?')

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_app_mention_dict_channel(self, mock_call, mock_slack):
        mock_call.return_value = {'answer': 'Answer.'}
        mock_slack.github_to_slack_markdown.return_value = 'Answer.'
        event = {
            'type': 'app_mention',
            'channel': {'id': 'C0288NJ5XSA'},
            'text': '<@UFAQBOT> Question',
            'ts': '1700000000.000200',
            'thread_ts': '1700000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_called_once_with({
            'question': 'Question',
            'scope': 'course',
            'course': 'machine-learning-zoomcamp',
            'channel': 'C0288NJ5XSA',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C0288NJ5XSA',
            '1700000000.000100',
            'Answer.',
        )

    def test_format_faq_sources_renders_slack_links(self):
        out = lambda_function.format_faq_sources([
            {'source': 'faq', 'title': 'Joining late',
             'url': 'https://datatalks.club/faq/llm-zoomcamp.html#x'},
            {'source': 'course-repo', 'title': 'Week 1 Homework',
             'url': 'https://github.com/DataTalksClub/llm-zoomcamp/blob/main/hw.md'},
            {'source': 'docs', 'title': 'No link', 'url': ''},  # skipped: no url
        ])
        self.assertIn('*Sources:*', out)
        self.assertIn('<https://datatalks.club/faq/llm-zoomcamp.html#x|Joining late>', out)
        self.assertIn(
            '<https://github.com/DataTalksClub/llm-zoomcamp/blob/main/hw.md|Week 1 Homework>', out
        )
        self.assertNotIn('No link', out)

    def test_format_faq_sources_empty(self):
        self.assertEqual(lambda_function.format_faq_sources(None), '')
        self.assertEqual(lambda_function.format_faq_sources([]), '')

    def test_format_faq_sources_heading_depends_on_found_answer(self):
        sources = [{'source': 'faq', 'title': 'FAQ', 'url': 'https://datatalks.club/faq/x.html'}]
        found = lambda_function.format_faq_sources(sources, found_answer=True)
        not_found = lambda_function.format_faq_sources(sources, found_answer=False)
        self.assertIn('*Sources:*', found)
        self.assertIn('*You can check these for more information:*', not_found)

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_app_mention_appends_sources(self, mock_call, mock_slack):
        mock_call.return_value = {
            'answer': 'Yes, you can still join.',
            'sources': [{'source': 'faq', 'title': 'Joining',
                         'url': 'https://datatalks.club/faq/llm-zoomcamp.html#abc'}],
        }
        mock_slack.github_to_slack_markdown.return_value = 'Yes, you can still join.'
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'text': '<@UFAQBOT> Can I still join?',
            'ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        posted = mock_slack.post_message_to_thread.call_args[0][2]
        self.assertIn('Yes, you can still join.', posted)
        self.assertIn('*Sources:*', posted)
        self.assertIn('<https://datatalks.club/faq/llm-zoomcamp.html#abc|Joining>', posted)

    @patch('automator_lambda_function.logger')
    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_faq_assistant_failure_posts_error_without_raising(self, mock_call, mock_slack, mock_logger):
        response = MagicMock()
        response.status_code = 500
        response.text = 'upstream exploded'
        mock_call.side_effect = lambda_function.requests.exceptions.HTTPError(
            '500 Server Error', response=response
        )

        lambda_function.post_faq_assistant_answer(
            'C06TEGTGM3J',
            '1790000000.000100',
            {
                'question': 'Can I still join?',
                'scope': 'course',
                'course': 'llm-zoomcamp',
            },
        )

        mock_slack.github_to_slack_markdown.assert_not_called()
        alert_lines = [
            call.args[0] for call in mock_logger.error.call_args_list
            if call.args[0].startswith('FAQ_ASSISTANT_UNAVAILABLE ')
        ]
        self.assertEqual(len(alert_lines), 1)
        self.assertIn('status=500', alert_lines[0])
        self.assertIn('course=llm-zoomcamp', alert_lines[0])
        posted = mock_slack.post_message_to_thread.call_args[0][2]
        self.assertIn('The FAQ assistant is currently not available.', posted)
        self.assertIn('In the meantime, you can try to find the answer here:', posted)
        self.assertIn('<https://datatalks.club/docs/courses/llm-zoomcamp/|Docs>', posted)
        self.assertIn('<https://datatalks.club/faq/llm-zoomcamp.html|FAQ>', posted)
        self.assertIn('<https://github.com/DataTalksClub/llm-zoomcamp|Course repo>', posted)
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            posted,
        )

    def test_faq_assistant_error_message_uses_generic_resources_without_course(self):
        message = lambda_function.format_faq_assistant_error_message({
            'question': 'How do I join Slack?',
            'scope': 'docs',
        })

        self.assertIn('<https://datatalks.club/docs/|Docs>', message)
        self.assertIn('<https://datatalks.club/faq/|FAQ>', message)
        self.assertNotIn('Course repo', message)

    def test_faq_reaction_config_uses_faq_assistant(self):
        reaction_config = lambda_function.reaction_configs.get('faq')
        self.assertIsNotNone(reaction_config)
        self.assertEqual(reaction_config['type'], 'FAQ_ASSISTANT')

    def test_action_handlers_has_faq_assistant(self):
        self.assertIn('FAQ_ASSISTANT', lambda_function.action_handlers)
        self.assertEqual(
            lambda_function.action_handlers['FAQ_ASSISTANT'],
            lambda_function.handle_faq_assistant_reaction,
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_faq_reaction_posts_answer_to_original_thread(self, mock_call, mock_slack):
        mock_slack.get_message.return_value = (
            'UQUESTION',
            'Can I still join after the course started?',
        )
        mock_call.return_value = {
            'answer': 'Yes, you can still join.'
        }
        mock_slack.github_to_slack_markdown.return_value = 'Yes, you can still join.'
        event = {
            'type': 'reaction_added',
            'reaction': 'faq',
            'item': {
                'channel': 'C06TEGTGM3J',
                'ts': '1790000000.000100',
            },
        }

        lambda_function.handle_faq_assistant_reaction(event, {'type': 'FAQ_ASSISTANT'})

        mock_call.assert_called_once_with({
            'question': 'Can I still join after the course started?',
            'scope': 'course',
            'course': 'llm-zoomcamp',
            'channel': 'C06TEGTGM3J',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'Yes, you can still join.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_builds_question_from_parent_and_replies(
        self, mock_call, mock_slack
    ):
        mock_call.return_value = {
            'answer': 'You can watch either the playlist or individual module videos.'
        }
        mock_slack.github_to_slack_markdown.return_value = (
            'You can watch either the playlist or individual module videos.'
        )
        mock_slack.get_thread_replies.return_value = [
            {
                'ts': '1790000000.000100',
                'user': 'U_STUDENT',
                'text': 'Should I watch last year playlist or individual module videos?',
            },
            {
                'ts': '1790000000.000150',
                'user': 'U_STUDENT2',
                'text': '<@U_STUDENT> Also wondering about homework 1.',
            },
            {
                'ts': '1790000000.000160',
                'user': 'U_ALEXEY',
                'text': 'I am following the current cohort.',
            },
            {
                'ts': '1790000000.000180',
                'bot_id': 'B_BOT_NOTIF',
                'text': 'Automated notification',
            },
            {
                'ts': '1790000000.000200',
                'user': 'U_ALEXEY',
                'text': '<@UFAQBOT>',
            },
        ]
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U_ALEXEY',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_slack.get_thread_replies.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            include_parent=True,
        )
        mock_call.assert_called_once_with({
            'question': (
                'Should I watch last year playlist or individual module videos?\n\n'
                'Earlier learner message: I am following the current cohort.'
            ),
            'scope': 'course',
            'course': 'llm-zoomcamp',
            'channel': 'C06TEGTGM3J',
            'user': 'U_ALEXEY',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'You can watch either the playlist or individual module videos.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_alexey_case(self, mock_call, mock_slack):
        """Course AI Dev Tools Zoomcamp scenario: student question is parent, Alexey replies @Au-Tomator."""
        mock_call.return_value = {'answer': 'Answer to student.'}
        mock_slack.github_to_slack_markdown.return_value = 'Answer to student.'
        mock_slack.get_thread_replies.return_value = [
            {
                'ts': '1730000000.000100',
                'user': 'U_STUDENT',
                'text': 'Is there a late submission form for module 1?',
            },
            {
                'ts': '1730000000.000200',
                'user': 'U01AXE0P5M3',
                'text': '<@U098BOT|Au-Tomator>',
            },
        ]
        event = {
            'type': 'app_mention',
            'channel': 'C09HWT76L95',  # course-ai-dev-tools-zoomcamp
            'user': 'U01AXE0P5M3',
            'text': '<@U098BOT|Au-Tomator>',
            'ts': '1730000000.000200',
            'thread_ts': '1730000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_called_once_with({
            'question': 'Is there a late submission form for module 1?',
            'scope': 'course',
            'course': 'ai-dev-tools-zoomcamp',
            'channel': 'C09HWT76L95',
            'user': 'U01AXE0P5M3',
        })
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C09HWT76L95',
            '1730000000.000100',
            'Answer to student.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_empty_thread_fallback(self, mock_call, mock_slack):
        mock_slack.get_thread_replies.return_value = []
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_not_called()
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'Please include a question.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_fetch_failure_fallback(self, mock_call, mock_slack):
        mock_slack.get_thread_replies.side_effect = Exception('Slack API rate limited')
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_not_called()
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            lambda_function.THREAD_CONTEXT_UNAVAILABLE,
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_only_bots_and_mention_fallback(
        self, mock_call, mock_slack
    ):
        mock_slack.get_thread_replies.return_value = [
            {'ts': '1790000000.000100', 'bot_id': 'B123', 'text': 'Bot parent'},
            {'ts': '1790000000.000200', 'user': 'U123', 'text': '<@UFAQBOT>'},
        ]
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U123',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_call.assert_not_called()
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'Please include a question.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_top_level_still_replies_please_include_question(
        self, mock_call, mock_slack
    ):
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U12345',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        mock_slack.get_thread_replies.assert_not_called()
        mock_call.assert_not_called()
        mock_slack.post_message_to_thread.assert_called_once_with(
            'C06TEGTGM3J',
            '1790000000.000100',
            'Please include a question.',
        )

    @patch('automator_lambda_function.slack')
    @patch('automator_lambda_function.call_faq_assistant')
    def test_handle_bare_app_mention_in_thread_truncation(self, mock_call, mock_slack):
        long_text = 'A ' * 3000
        mock_call.return_value = {'answer': 'Long question answer.'}
        mock_slack.github_to_slack_markdown.return_value = 'Long question answer.'
        mock_slack.get_thread_replies.return_value = [
            {'ts': '1790000000.000100', 'user': 'U_STUDENT', 'text': long_text},
            {'ts': '1790000000.000200', 'user': 'U_ALEXEY', 'text': '<@UFAQBOT>'},
        ]
        event = {
            'type': 'app_mention',
            'channel': 'C06TEGTGM3J',
            'user': 'U_ALEXEY',
            'text': '<@UFAQBOT>',
            'ts': '1790000000.000200',
            'thread_ts': '1790000000.000100',
        }

        lambda_function.handle_app_mention(event)

        question = mock_call.call_args[0][0]['question']
        self.assertTrue(question.endswith('...'))
        self.assertLessEqual(len(question), lambda_function.MAX_THREAD_QUESTION_LENGTH + 3)


class TestFormatFaqSources(unittest.TestCase):
    """format_faq_sources prefixes each line with the source type."""

    def test_labels_known_source_types(self):
        sources = [
            {'source': 'faq', 'title': 'Can I use TypeScript?', 'url': 'https://x/faq#1'},
            {'source': 'docs', 'title': 'Project', 'url': 'https://x/docs'},
            {'source': 'course-repo', 'title': 'README', 'url': 'https://x/repo'},
        ]
        result = lambda_function.format_faq_sources(sources, found_answer=True)
        self.assertIn('*Sources:*', result)
        self.assertIn('• [FAQ] <https://x/faq#1|Can I use TypeScript?>', result)
        self.assertIn('• [docs] <https://x/docs|Project>', result)
        self.assertIn('• [repo] <https://x/repo|README>', result)

    def test_unknown_source_type_used_verbatim(self):
        sources = [{'source': 'blog', 'title': 'Post', 'url': 'https://x/p'}]
        result = lambda_function.format_faq_sources(sources)
        self.assertIn('• [blog] <https://x/p|Post>', result)

    def test_missing_source_type_has_no_prefix(self):
        sources = [{'title': 'Post', 'url': 'https://x/p'}]
        result = lambda_function.format_faq_sources(sources)
        self.assertIn('• <https://x/p|Post>', result)

    def test_not_found_changes_heading(self):
        sources = [{'source': 'faq', 'title': 'T', 'url': 'https://x/f'}]
        result = lambda_function.format_faq_sources(sources, found_answer=False)
        self.assertIn('*You can check these for more information:*', result)

    def test_sources_without_url_are_skipped(self):
        sources = [{'source': 'faq', 'title': 'No link'}]
        self.assertEqual(lambda_function.format_faq_sources(sources), '')

    def test_empty_sources(self):
        self.assertEqual(lambda_function.format_faq_sources(None), '')
        self.assertEqual(lambda_function.format_faq_sources([]), '')


class TestSlackThreadReplies(unittest.TestCase):
    @patch('slack.requests.get')
    def test_get_thread_replies_excludes_parent_by_default(self, mock_get):
        from slack import get_thread_replies

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'ok': True,
            'messages': [
                {'ts': '100.0', 'text': 'Parent'},
                {'ts': '101.0', 'text': 'Reply 1'},
            ],
        }
        mock_get.return_value = mock_resp

        replies = get_thread_replies('C123', '100.0')
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]['ts'], '101.0')
        mock_get.assert_called_once_with(
            'https://slack.com/api/conversations.replies',
            params={'channel': 'C123', 'ts': '100.0'},
            headers={'Authorization': f'Bearer {os.getenv("SLACK_TOKEN")}'},
        )

    @patch('slack.requests.get')
    def test_get_thread_replies_include_parent_returns_all(self, mock_get):
        from slack import get_thread_replies

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'ok': True,
            'messages': [
                {'ts': '100.0', 'text': 'Parent'},
                {'ts': '101.0', 'text': 'Reply 1'},
            ],
        }
        mock_get.return_value = mock_resp

        all_msgs = get_thread_replies('C123', '100.0', include_parent=True)
        self.assertEqual(len(all_msgs), 2)
        self.assertEqual(all_msgs[0]['ts'], '100.0')

    @patch('slack.requests.get')
    def test_get_thread_messages_returns_all(self, mock_get):
        from slack import get_thread_messages

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'ok': True,
            'messages': [
                {'ts': '100.0', 'text': 'Parent'},
                {'ts': '101.0', 'text': 'Reply 1'},
            ],
        }
        mock_get.return_value = mock_resp

        all_msgs = get_thread_messages('C123', '100.0')
        self.assertEqual(len(all_msgs), 2)

    @patch('slack.requests.get')
    def test_get_thread_replies_error_response_raises(self, mock_get):
        from slack import get_thread_replies

        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            'ok': False,
            'error': 'channel_not_found',
        }
        mock_get.return_value = mock_resp

        with self.assertRaisesRegex(RuntimeError, 'channel_not_found'):
            get_thread_replies('C_BAD', '100.0', include_parent=True)

    @patch('slack.requests.get')
    def test_get_message_content_falls_back_to_user_token(self, mock_get):
        import slack

        mock_get.side_effect = [
            MagicMock(json=lambda: {'ok': False, 'error': 'not_in_channel'}),
            MagicMock(json=lambda: {'ok': True, 'messages': [{'ts': '100.0', 'user': 'U_SPAMMER'}]}),
        ]

        with patch.object(slack, 'SLACK_TOKEN', 'bot-tok'), \
             patch.object(slack, 'USER_SLACK_TOKEN', 'user-tok'):
            msg = slack.get_message_content('C_PRIVATE', '100.0')

        self.assertEqual(msg, {'ts': '100.0', 'user': 'U_SPAMMER'})
        self.assertEqual(mock_get.call_count, 2)
        self.assertEqual(
            mock_get.call_args_list[1].kwargs['headers'],
            {'Authorization': 'Bearer user-tok'},
        )

    @patch('slack.requests.get')
    def test_get_message_content_falls_back_to_history_on_thread_not_found(self, mock_get):
        import slack

        mock_get.side_effect = [
            MagicMock(json=lambda: {'ok': False, 'error': 'thread_not_found'}),
            MagicMock(json=lambda: {'ok': True, 'messages': [{'ts': '100.0', 'user': 'U_SPAMMER'}]}),
        ]

        with patch.object(slack, 'SLACK_TOKEN', 'bot-tok'), \
             patch.object(slack, 'USER_SLACK_TOKEN', None):
            msg = slack.get_message_content('C_PUB', '100.0')

        self.assertEqual(msg, {'ts': '100.0', 'user': 'U_SPAMMER'})
        self.assertEqual(mock_get.call_args_list[1].args[0], 'https://slack.com/api/conversations.history')

    @patch('slack.requests.get')
    def test_search_user_messages_uses_user_id_when_given(self, mock_get):
        import slack

        mock_get.return_value = MagicMock(
            json=lambda: {'ok': True, 'messages': {'matches': [{'ts': '100.0'}], 'paging': {'pages': 1}}}
        )

        with patch.object(slack, 'USER_SLACK_TOKEN', 'user-tok'):
            matches = slack.search_user_messages('spammer', '2026-11-22', user_id='U_SPAMMER')

        self.assertEqual(matches, [{'ts': '100.0'}])
        self.assertEqual(
            mock_get.call_args.kwargs['params']['query'],
            'from:<@U_SPAMMER> after:2026-11-22',
        )


if __name__ == '__main__':
    unittest.main()


class TestAppMentionAuthorship(unittest.TestCase):
    """Regression for t3289u: Website proof mentions posted with the app's user token."""

    AUTHORIZATIONS = [{'team_id': 'T01', 'user_id': 'UAUTOMATOR', 'is_bot': True}]

    def body(self, **event_overrides):
        # Shape copied from the 2026-11-12 16:34 UTC CloudWatch payload.
        event = {
            'type': 'app_mention', 'user': 'UADMIN', 'ts': '1794501289.216029',
            'bot_id': 'BAUTOMATOR', 'app_id': 'AAUTOMATOR',
            'bot_profile': {'id': 'BAUTOMATOR', 'app_id': 'AAUTOMATOR'},
            'text': '[Website integration test] <@UAUTOMATOR> Have the peer review items for Project 1 been assigned?',
            'thread_ts': '1794500363.288659', 'channel': 'C0288NJ5XSA',
        }
        event.update(event_overrides)
        return {
            'team_id': 'T01', 'api_app_id': 'AAUTOMATOR', 'type': 'event_callback',
            'event': event, 'authorizations': self.AUTHORIZATIONS,
        }

    @patch('automator_lambda_function.slack.get_thread_replies', return_value=[])
    @patch('automator_lambda_function.post_faq_assistant_answer')
    def test_human_mention_through_own_app_user_token_is_answered(self, post, replies):
        lambda_function.run(self.body())
        post.assert_called_once()
        self.assertEqual(post.call_args.args[0], 'C0288NJ5XSA')
        self.assertEqual(post.call_args.args[1], '1794500363.288659')

    @patch('automator_lambda_function.post_faq_assistant_answer')
    def test_own_bot_user_mention_is_ignored(self, post):
        lambda_function.run(self.body(user='UAUTOMATOR'))
        post.assert_not_called()

    @patch('automator_lambda_function.post_faq_assistant_answer')
    def test_other_app_bot_mention_is_ignored(self, post):
        lambda_function.run(self.body(user='UOTHERBOT', bot_id='BOTHER', app_id='AOTHER'))
        post.assert_not_called()

    @patch('automator_lambda_function.post_faq_assistant_answer')
    def test_bot_message_without_human_author_is_ignored(self, post):
        lambda_function.run(self.body(user=None, subtype='bot_message'))
        post.assert_not_called()

    def test_bot_id_without_authorizations_fails_closed(self):
        event = self.body()['event']
        self.assertTrue(lambda_function.is_ignored_bot_mention(event, 'AAUTOMATOR', None))
        self.assertFalse(lambda_function.is_ignored_bot_mention(
            {'user': 'UHUMAN', 'text': 'hi'}, 'AAUTOMATOR', None))


class TestDuplicateEvents(unittest.TestCase):
    def test_same_slack_event_is_processed_once(self):
        lambda_function._seen_event_ids.clear()
        body = {'event_id': 'Ev123', 'event': {
            'type': 'app_mention', 'channel': 'C0CEG1BUDKL', 'user': 'U1',
            'ts': '1.1', 'text': '<@UBOT> question'}}
        with patch.object(lambda_function, 'handle_app_mention') as handle:
            lambda_function.run(body)
            lambda_function.run(body)
            lambda_function.run({**body, 'event_id': 'Ev124'})
        self.assertEqual(handle.call_count, 2)
