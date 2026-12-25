import os
import re
import time
import json
from datetime import datetime, timedelta

import requests
import yaml

import util
import groqu
import slack
from deletion_audit import ban_connections
from slack import MessageAlreadyAbsent, is_permanent_error, short_reason
import website_context
from logs import logger


FAKE_DELETE = os.getenv('FAKE_DELETE', '0') == '1'
CONFIG_FILE = os.getenv('CONFIG_FILE', 'config.yaml')
FAQ_ASSISTANT_URL = os.getenv('FAQ_ASSISTANT_URL', '').strip()
FAQ_ASSISTANT_SHARED_SECRET = os.getenv('FAQ_ASSISTANT_SHARED_SECRET', '')
FAQ_ASSISTANT_TIMEOUT = int(os.getenv('FAQ_ASSISTANT_TIMEOUT', '55'))
MAX_THREAD_QUESTION_LENGTH = 4000
FAQ_ASSISTANT_ERROR_MESSAGE = (
    'The FAQ assistant is currently not available. '
    'In the meantime, you can try to find the answer here:'
)
FAQ_ASSISTANT_UNAVAILABLE_MARKER = 'FAQ_ASSISTANT_UNAVAILABLE'
FAQ_ASSISTANT_GENERIC_RESOURCES = {
    'docs': 'https://datatalks.club/docs/',
    'faq': 'https://datatalks.club/faq/',
}



with open(CONFIG_FILE, 'r') as f_in:
    config = yaml.safe_load(f_in)


reaction_configs = {}

for c in config['reactions']:
    reaction = c['reaction']
    reaction_configs[reaction] = c


def get_channel_name(channel_id):
    return config['channels'].get(channel_id, None)


def clean_app_mention_text(text):
    text = re.sub(r'<@[A-Za-z0-9_]+(?:\|[^>]+)?>', ' ', text or '')
    text = re.sub(r'[^\S\r\n]+', ' ', text)
    text = re.sub(r' *(\n+) *', r'\1', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def faq_assistant_endpoint():
    if not FAQ_ASSISTANT_URL:
        return None
    if FAQ_ASSISTANT_URL.rstrip('/').endswith('/ask'):
        return FAQ_ASSISTANT_URL
    return f'{FAQ_ASSISTANT_URL.rstrip("/")}/ask'


def course_for_channel(channel_id):
    channel_name = get_channel_name(channel_id)
    course_mapping = (config.get('faq_assistant') or {}).get('courses') or {}
    return course_mapping.get(channel_name)


def build_faq_assistant_payload(event):
    channel = event.get('channel')
    if isinstance(channel, dict):
        channel = channel.get('id')
    return build_faq_assistant_payload_for_question(
        channel,
        event.get('text', ''),
        user=event.get('user'),
    )


def build_faq_assistant_payload_for_question(channel, question, user=None):
    course = course_for_channel(channel)
    payload = {
        'question': clean_app_mention_text(question),
        'scope': 'course' if course else 'docs',
    }

    if course:
        payload['course'] = course
    if channel:
        payload['channel'] = channel
    if user:
        payload['user'] = user

    return payload


def call_faq_assistant(payload):
    endpoint = faq_assistant_endpoint()
    if not endpoint:
        logger.info('FAQ_ASSISTANT_URL is not set; skipping FAQ assistant request')
        return None

    headers = {}
    if FAQ_ASSISTANT_SHARED_SECRET:
        headers['x-faq-assistant-secret'] = FAQ_ASSISTANT_SHARED_SECRET

    response = requests.post(
        endpoint, json=payload, headers=headers, timeout=FAQ_ASSISTANT_TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def faq_assistant_fallback_resources(payload):
    course = payload.get('course')
    if not course:
        return FAQ_ASSISTANT_GENERIC_RESOURCES

    return {
        'docs': f'https://datatalks.club/docs/courses/{course}/',
        'faq': f'https://datatalks.club/faq/{course}.html',
        'repo': f'https://github.com/DataTalksClub/{course}',
    }


def format_faq_assistant_error_message(payload):
    resources = faq_assistant_fallback_resources(payload)
    lines = [
        f"- <{resources['docs']}|Docs>",
        f"- <{resources['faq']}|FAQ>",
    ]
    if resources.get('repo'):
        lines.append(f"- <{resources['repo']}|Course repo>")

    return (
        f'{FAQ_ASSISTANT_ERROR_MESSAGE}\n\n'
        + '\n'.join(lines)
    )


def post_faq_assistant_answer(channel, thread_ts, payload):
    if not channel or not thread_ts:
        logger.info('FAQ assistant request missing channel or ts')
        return

    if not payload['question']:
        slack.post_message_to_thread(
            channel, thread_ts,
            'Please include a question.'
        )
        return

    logger.info(
        f"FAQ assistant request: scope={payload['scope']} "
        f"course={payload.get('course', '')}"
    )
    payload = website_context.enrich(payload, config, slack)
    try:
        answer = call_faq_assistant(payload)
    except requests.RequestException as exc:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
        body = getattr(response, 'text', '') if response is not None else ''
        # FAQ_ASSISTANT_UNAVAILABLE is matched by a CloudWatch metric filter
        # (aws-infra main/automator) that alarms to operator-alerts; keep the
        # token stable.
        logger.error(
            f"{FAQ_ASSISTANT_UNAVAILABLE_MARKER} FAQ assistant request failed: "
            f"status={status} course={payload.get('course', '')} "
            f"channel={channel} error={exc} body={body[:500]}"
        )
        slack.post_message_to_thread(
            channel, thread_ts, format_faq_assistant_error_message(payload)
        )
        return

    if not answer:
        return

    message = answer.get('answer') or "I couldn't find an answer."
    message = slack.github_to_slack_markdown(message)
    message += format_faq_sources(answer.get('sources'), answer.get('found_answer', True))
    slack.post_message_to_thread(channel, thread_ts, message)


# Display labels for the FAQ assistant's structured `source` types.
FAQ_SOURCE_LABELS = {'faq': 'FAQ', 'docs': 'docs', 'course-repo': 'repo', 'website': 'DTC website'}


def format_faq_sources(sources, found_answer=True):
    """Render the FAQ assistant's structured sources as Slack mrkdwn links.

    When the assistant found an answer these are its citations; otherwise they are
    suggested resources, so the heading changes accordingly. Each line is prefixed
    with the source type (FAQ / docs / repo) so the reader can tell how authoritative
    it is.
    """
    lines = []
    for source in (sources or []):
        if not source.get('url'):
            continue
        title = source.get('title') or source.get('source') or 'source'
        kind = source.get('source')
        label = FAQ_SOURCE_LABELS.get(kind, kind)
        prefix = f'[{label}] ' if label else ''
        lines.append(f"• {prefix}<{source['url']}|{title}>")
    if not lines:
        return ''
    heading = '*Sources:*' if found_answer else '*You can check these for more information:*'
    return f'\n\n{heading}\n' + '\n'.join(lines)


def is_bot_message(msg):
    if not isinstance(msg, dict):
        return False
    if msg.get('bot_id'):
        return True
    if msg.get('subtype') == 'bot_message':
        return True
    if msg.get('user') == 'USLACKBOT':
        return True
    if msg.get('bot_profile'):
        return True
    if msg.get('app_id'):
        return True
    return False


COURSE_STAFF_HANDOFF = (
    "I may be wrong about this. Please ask the course staff in this channel to confirm."
)
THREAD_CONTEXT_UNAVAILABLE = (
    "I couldn't read the thread right now. Please try again or include your full question."
)
THREAD_NUDGE = re.compile(
    r'(?:please\s+)?(?:respond|reply|answer)(?:\s+to\s+me)?(?:\s+please)?'
    r'|(?:please\s+)?(?:help|help me|any updates?|any ideas?|bump|ping)'
    r'|thanks?(?:\s+you)?',
    re.IGNORECASE,
)
ANSWER_DISPUTE = re.compile(
    r"\b(?:there(?: is| are|'s) no|this is (?:wrong|incorrect)|"
    r"that(?: is|'s) (?:wrong|incorrect)|you(?: are|'re) (?:wrong|incorrect)|"
    r"your answer is (?:wrong|incorrect)|i disagree|"
    r"(?:i )?(?:still )?(?:can(?:not|'t)|could(?: not|n't)) (?:find|see|access)|"
    r"not the (?:right |correct )?(?:link|answer|page|form)|"
    r"(?:the|that|this) link (?:doesn't|does not) work)\b"
    r"|^no[,!.]",
    re.IGNORECASE,
)


def question_text(text):
    cleaned = clean_app_mention_text(text)
    plain = cleaned.strip(' .,!?')
    if not any(char.isalnum() for char in plain) or THREAD_NUDGE.fullmatch(plain):
        return ''
    return cleaned


def truncate_thread_text(text, limit):
    if len(text) <= limit:
        return text
    head = text[:limit - 3]
    word_boundary = max(head.rfind(' '), head.rfind('\n'))
    if word_boundary > len(head) // 2:
        head = head[:word_boundary]
    return head.rstrip() + '...'


def format_thread_question(root, history, latest):
    parts = [part for part in (root, *history, latest) if part]
    question = '\n\n'.join(parts)
    if len(question) <= MAX_THREAD_QUESTION_LENGTH:
        return question

    # Keep the original question and the newest relevant turns when space is tight.
    remaining = MAX_THREAD_QUESTION_LENGTH
    if root and (history or latest):
        root = truncate_thread_text(root, remaining // 2)
        remaining -= len(root) + 2
    elif root:
        return truncate_thread_text(root, remaining)

    recent = []
    for part in reversed([*history, latest] if latest else history):
        if remaining <= 3:
            break
        recent.append(truncate_thread_text(part, remaining))
        remaining -= len(recent[-1]) + 2
    return '\n\n'.join(([root] if root else []) + list(reversed(recent)))


def build_thread_question(messages, event, api_app_id, authorizations):
    """Build the FAQ question and check for a second dispute by this learner."""
    bot_users = {
        auth['user_id'] for auth in (authorizations or [])
        if auth.get('is_bot') and auth.get('user_id')
    }
    learner = event.get('user')
    root = ''
    history = []
    has_answer = False
    has_learner_message = False
    disputes = 0

    # Slack returns the parent followed by replies in timestamp order.
    for message in messages:
        ts = message.get('ts')
        if not ts or ts >= event['ts']:
            continue
        if message.get('user') in bot_users:
            answer = clean_app_mention_text(message.get('text'))
            if answer and answer not in {COURSE_STAFF_HANDOFF, THREAD_CONTEXT_UNAVAILABLE,
                                         'Please include a question.'}:
                history.append(f'Previous FAQ answer: {answer}')
                has_answer = True
        elif message.get('user') and (
            not is_bot_message(message)
            or (message.get('bot_id') and not is_ignored_bot_mention(
                message, api_app_id, authorizations
            ))
        ):
            text = question_text(message.get('text'))
            if ts == event['thread_ts']:
                root = text
            elif text and learner and message.get('user') == learner:
                history.append(f'Earlier learner message: {text}')
                has_learner_message = True
                if has_answer and ANSWER_DISPUTE.search(text):
                    disputes += 1

    latest = question_text(event.get('text'))
    if disputes and has_answer and ANSWER_DISPUTE.search(latest):
        return '', True

    if latest and (root or history):
        latest = f'Latest learner message: {latest}'
    # A previous bot answer alone does not establish a learner question.
    if not (root or latest or has_learner_message):
        return '', False
    return format_thread_question(root, history, latest), False


def is_ignored_bot_mention(event, api_app_id=None, authorizations=None):
    """Return True when an app_mention was not written by a human.

    A workspace user who posts through this app's own user token (for
    example the website live proof) gets this app's ``bot_id`` attached to the
    message even though ``user`` is the human. Those mentions are real
    questions. Mentions authored by this app's bot user, by other apps or
    without a human author are ignored so the bot never answers itself.
    """
    if event.get('subtype') == 'bot_message':
        return True
    bot_user_ids = {
        auth.get('user_id') for auth in (authorizations or [])
        if auth.get('is_bot') and auth.get('user_id')
    }
    if event.get('user') and event['user'] in bot_user_ids:
        return True
    if not event.get('bot_id'):
        return False
    if not event.get('user'):
        return True
    own_app = bool(api_app_id) and event.get('app_id') == api_app_id
    return not (own_app and bot_user_ids)


def handle_app_mention(event, team_id=None, api_app_id=None, authorizations=None):
    if is_ignored_bot_mention(event, api_app_id, authorizations):
        logger.info('Ignoring bot app_mention')
        return

    channel = event.get('channel')
    if isinstance(channel, dict):
        channel = channel.get('id')

    if not course_for_channel(channel):
        logger.info('Ignoring app_mention outside configured course channels')
        return

    event_ts = event.get('ts')
    thread_ts = event.get('thread_ts') or event_ts
    if not event_ts:
        logger.info('FAQ assistant mention missing ts')
        return

    question = question_text(event.get('text'))
    if thread_ts != event_ts:
        try:
            messages = slack.get_thread_replies(channel, thread_ts, include_parent=True)
        except Exception as exc:
            logger.warning(f"Failed to fetch thread replies for {channel} {thread_ts}: {exc}")
            if not question or ANSWER_DISPUTE.search(question):
                slack.post_message_to_thread(channel, thread_ts, THREAD_CONTEXT_UNAVAILABLE)
                return
        else:
            question, handoff = build_thread_question(messages, event, api_app_id, authorizations)
            if handoff:
                slack.post_message_to_thread(channel, thread_ts, COURSE_STAFF_HANDOFF)
                return

    payload = build_faq_assistant_payload_for_question(channel, question, user=event.get('user'))
    post_faq_assistant_answer(channel, thread_ts, payload)


def handle_faq_assistant_reaction(event, reaction_config):
    item = event.get('item') or {}
    channel = item.get('channel')
    thread_ts = item.get('ts')

    if not channel or not thread_ts:
        logger.info('faq reaction missing channel or ts')
        return

    _, original_message = slack.get_message(event)
    payload = build_faq_assistant_payload_for_question(
        channel, original_message, user=event.get('user'))
    post_faq_assistant_answer(channel, thread_ts, payload)
    

def handle_slack_post(event, reaction_config):
    channel_id = event['item']['channel']
    channel_name = get_channel_name(channel_id)

    if 'placeholders' in reaction_config:
        message = util.format_message(
            reaction_config['message'],
            reaction_config['placeholders'],
            channel_name
        )
        if message is None:
            return
    else:
        message = reaction_config['message']
    
    slack.post_message_thread(event, message)


def handle_remove_broadcast(event, reaction_config):
    """Remove a broadcasted thread message from channel (keeps it in the thread)"""
    item = event['item']
    channel = item['channel']
    ts = item['ts']
    
    # Get message details to check if it's a broadcasted thread reply
    message_details = slack.get_message_content(channel, ts)
    if not message_details:
        logger.info(f"Message not found for {channel} {ts}")
        return
    
    # Check if this is a broadcasted thread reply
    # A broadcasted reply has thread_ts != ts (it's a reply in a thread)
    thread_ts = message_details.get('thread_ts')
    is_broadcasted_reply = thread_ts is not None and thread_ts != ts
    
    if is_broadcasted_reply:
        # Remove the broadcasted message from the channel
        # (it will still remain in the thread)
        if FAKE_DELETE:
            logger.info(f"FAKE_DELETE broadcasted message for {channel} {ts}")
        else:
            slack.remove_message(channel, ts)
        logger.info(f"Removed broadcasted message from channel {channel} (kept in thread)")
    else:
        logger.info(f"Message {ts} is not a broadcasted reply, skipping removal")


def handle_delete_message(event, reaction_config):
    """Delete a message and optionally all its thread replies, sending DMs to affected users"""
    item = event['item']
    channel = item['channel']
    ts = item['ts']
    
    # Get parent message details
    message_details = slack.get_message_content(channel, ts)
    if not message_details:
        logger.info(f"Message not found for {channel} {ts}")
        return

    user = message_details.get('user')
    original_message = message_details.get('text', '')
    # Escape curly braces in user message to avoid format string issues
    original_message = original_message.replace('{', '{{').replace('}', '}}')
    
    # Skip if there's no user (e.g., bot message or deleted message)
    if not user:
        logger.info(f"Message has no user for {channel} {ts}")
        return
    
    # Handle thread messages if thread_message is configured
    thread_message_pattern = reaction_config.get('thread_message')
    if thread_message_pattern:
        # Get thread replies
        thread_replies = slack.get_thread_replies(channel, ts)
        
        # Delete all thread replies first
        for reply in thread_replies:
            reply_user = reply.get('user')
            reply_ts = reply['ts']
            
            if reply_user:  # Only process messages with a user (not bot messages)
                # Send DM to thread reply author
                thread_values = {
                    'user': reply_user,
                    'channel': channel,
                }
                
                if 'placeholders' in reaction_config:
                    thread_values.update(reaction_config['placeholders'])
                
                thread_dm = util.format_message(thread_message_pattern, thread_values, channel)
                
                if thread_dm:
                    try:
                        slack.send_dm(reply_user, thread_dm)
                    except Exception as exc:
                        logger.warning(f'Thread reply notification failed: {exc}')
                
            # Delete every reply, including bot replies, with its audit context.
            if FAKE_DELETE:
                logger.info(f"FAKE_DELETE thread reply for {channel} {reply_ts}")
            else:
                result = slack.remove_message(channel, reply_ts, thread_ts=ts)
                if isinstance(result, dict) and not result.get('ok'):
                    raise RuntimeError('Thread reply deletion failed; parent retained')
    
    # Now handle the parent message
    message_pattern = reaction_config['message']
    
    values = {
        'user': user,
        'user_message': original_message,
        'channel': channel,
    }
    
    if 'placeholders' in reaction_config:
        values.update(reaction_config['placeholders'])
    
    message_dm = util.format_message(message_pattern, values, channel)
    
    if message_dm:
        slack.send_dm(user, message_dm)
    
    # Delete the parent message
    if FAKE_DELETE:
        logger.info(f"FAKE_DELETE for {channel} {ts}")
    else:
        slack.remove_message(channel, ts)


def handle_ask_ai(event, reaction_config):
    user, original_message = slack.get_message(event)
    # Escape curly braces in user message to avoid format string issues
    original_message = original_message.replace('{', '{{').replace('}', '}}')

    prompt = reaction_config['prompt_template'].format(user_message=original_message)
    model = reaction_config['model']

    ai_response = groqu.ai_request(prompt, model)
    ai_response = slack.github_to_slack_markdown(ai_response)

    logger.info("response from GROQ: " + ai_response)

    message = reaction_config['answer_template'].format(user=user, ai_response=ai_response)

    slack.post_message_thread(event, message)


def handle_repost_to_thread_and_delete(event, reaction_config):
    """Repost the original message to the thread with a custom message, then delete from channel"""
    item = event['item']
    channel = item['channel']
    ts = item['ts']
    channel_name = get_channel_name(channel)
    
    # Get the original message content
    message_details = slack.get_message_content(channel, ts)
    if not message_details:
        logger.info(f"Message not found for {channel} {ts}")
        return
    
    user = message_details.get('user')
    original_message = message_details.get('text', '')
    
    # Skip if there's no user (e.g., bot message or deleted message)
    if not user:
        logger.info(f"Message has no user for {channel} {ts}")
        return
    
    # Escape curly braces in user message to avoid format string issues
    original_message_escaped = original_message.replace('{', '{{').replace('}', '}}')
    
    # Format the thread message with placeholders
    message_pattern = reaction_config['message']

    values = {
        'user': user,
        'user_message': original_message_escaped,
        'channel': channel,
    }

    if 'placeholders' in reaction_config:
        # Resolve channel-specific placeholders (e.g., link for the channel)
        resolved_placeholders = util.prepare_values(
            reaction_config['placeholders'],
            channel_name
        )
        if resolved_placeholders is None:
            logger.info(f"No placeholder matched for channel {channel_name}")
            return
        # Merge with values
        values.update(resolved_placeholders)

    # Format the message with all placeholders
    thread_message = util.handle_qoutes(message_pattern, values)
    thread_message = thread_message.format(**values)
    
    # Post the message to the thread
    slack.post_message_thread(event, thread_message)
    logger.info(f"Reposted message to thread for {channel} {ts}")
    
    # Delete the original message from the channel
    if FAKE_DELETE:
        logger.info(f"FAKE_DELETE for {channel} {ts}")
    else:
        slack.remove_message(channel, ts)
    logger.info(f"Deleted original message from channel {channel} (kept in thread)")


DELETED, ABSENT, FAILED = 'deleted', 'absent', 'failed'


def _delete_outcome(channel, ts, thread_ts=None):
    """Return (DELETED|ABSENT|FAILED, reason). ABSENT needs a successful read."""
    if FAKE_DELETE:
        logger.info(f"FAKE_DELETE for {channel} {ts}")
        return DELETED, ''

    try:
        if thread_ts and thread_ts != ts:
            response = slack.remove_message(channel, ts, thread_ts=thread_ts)
        else:
            response = slack.remove_message(channel, ts)
    except MessageAlreadyAbsent:
        logger.info(f'Already absent: {channel} {ts}')
        return ABSENT, ''
    except Exception as exc:
        logger.warning(f"delete raised for {channel} {ts}: {exc}")
        try:
            if slack.is_message_absent(channel, ts, thread_ts=thread_ts) is True:
                logger.info(f'Already absent: {channel} {ts}')
                return ABSENT, ''
        except Exception:
            pass
        return FAILED, short_reason(exc)

    if isinstance(response, dict) and not response.get('ok', False):
        logger.info(
            f"delete failed for {channel} {ts}: {response.get('error')}"
        )
        return FAILED, str(response.get('error') or 'unknown')

    return DELETED, ''


def _delete_message(channel, ts, thread_ts=None):
    return _delete_outcome(channel, ts, thread_ts=thread_ts)[0] != FAILED


def _message_key(message):
    channel = message.get('channel')
    if isinstance(channel, dict):
        channel = channel.get('id')

    return channel, message.get('ts')


def _seed_ban_message(channel, ts, message_details):
    seed = {
        'channel': {'id': channel},
        'ts': ts,
        'text': message_details.get('text', ''),
    }

    thread_ts = message_details.get('thread_ts')
    if thread_ts:
        seed['thread_ts'] = thread_ts

    return seed


def _format_reply_notification(template, reply_user, channel, reply_text):
    escaped = reply_text.replace('{', '{{').replace('}', '}}')
    values = {
        'user': reply_user,
        'channel': channel,
        'user_message': escaped,
    }
    rendered = util.handle_qoutes(template, values)
    return rendered.format(**values)


def _format_admin_summary(template, target_user_id, user_info, parent_deleted,
                         replies_deleted, admin_url, status='completed',
                         already_absent=0):
    profile = (user_info or {}).get('profile', {})
    updated_ts = (user_info or {}).get('updated')
    updated_str = datetime.utcfromtimestamp(updated_ts).strftime('%Y-%m-%d') if updated_ts else 'unknown'

    values = {
        'target_user': target_user_id,
        'target_user_id': target_user_id,
        'display_name': profile.get('display_name') or '',
        'real_name': profile.get('real_name') or '',
        'email': profile.get('email') or '',
        'updated': updated_str,
        'deleted_count': parent_deleted,
        'thread_deleted_count': replies_deleted,
        'admin_url': admin_url,
        'status': status,
        'already_absent_count': already_absent,
    }
    rendered = template.format(**values)
    if '{status}' not in template:
        rendered = f'*Ban cleanup {status}*\n' + rendered
    return rendered


def _build_admin_summary_blocks(summary, target_user_id, admin_url):
    blocks = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": summary},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Target user ID for copying:*\n```{target_user_id}```",
            },
        },
    ]

    if admin_url:
        blocks.append({
            "type": "actions",
            "elements": [{
                "type": "button",
                "text": {"type": "plain_text", "text": "Open admin members"},
                "url": admin_url,
                "action_id": "open_admin_members",
                "value": target_user_id,
                "style": "primary",
            }],
        })

    return blocks



def _format_ban_connections(accounts):
    if accounts is None:
        return 'Connected accounts could not be checked.'
    if not accounts:
        return 'No connected accounts recorded.'
    labels = {'inviter': 'Direct inviter', 'approver': 'Human approver'}
    lines = ['*Connected accounts*']
    for account in accounts:
        member = account['user_id']
        roles = ' / '.join(labels[role] for role in labels if role in account['roles'])
        lines.append(f'{roles}: <https://datatalks-club.slack.com/team/{member}|{member}>')
    return '\n'.join(lines)


def handle_ban_user(event, reaction_config):
    """Delete recent messages from a spammer (no DM to them),
    notify innocent thread participants, and DM the reacting moderator
    with a cleanup summary and admin-panel link."""
    item = event['item']
    channel = item['channel']
    ts = item['ts']
    moderator = event.get('user')

    try:
        message_details = slack.get_message_content(channel, ts)
    except Exception as exc:
        logger.warning(f'Ban: reacted message lookup failed: {exc}')
        message_details = None
    target_user_id = (message_details or {}).get('user') or event.get('item_user')
    if not target_user_id:
        raise RuntimeError(f'Ban: reacted message user unavailable for {channel} {ts}')

    if target_user_id in set(config.get('admins', [])):
        logger.info(f"Ban: refusing to act on admin {target_user_id}")
        return

    archive_context = slack.deletion_context.get() or {}
    context_token = slack.deletion_context.set({
        **archive_context, 'ban_target_slack_user_id': target_user_id,
    })
    try:
        _clean_up_banned_member(channel, ts, moderator, message_details, target_user_id, reaction_config)
    finally:
        slack.deletion_context.reset(context_token)


def _clean_up_banned_member(channel, ts, moderator, message_details, target_user_id, reaction_config):
    try:
        user_info = slack.get_user_info(target_user_id) or {}
    except Exception as exc:
        logger.warning(f'Ban: optional user profile unavailable: {exc}')
        user_info = {}
    username = user_info.get('name') or user_info.get('profile', {}).get('display_name')

    lookback_hours = int(reaction_config.get('lookback_hours', 24))
    # search.messages 'after:' is day-granular and exclusive; pad by 1 day
    # and then filter by exact timestamp to honor lookback_hours precisely.
    pad_days = lookback_hours // 24 + 1
    after_date = (datetime.utcnow() - timedelta(days=pad_days)).strftime('%Y-%m-%d')
    cutoff_ts = time.time() - lookback_hours * 3600

    # failures: identified messages that may still be present.
    # gaps: places discovery could not read, so the cleanup is not complete.
    failures = []
    gaps = []
    search_matches = []
    if username or target_user_id:
        try:
            search_matches = slack.search_user_messages(
                username, after_date, user_id=target_user_id
            )
            search_matches = [
                m for m in search_matches
                if float(m.get('ts', 0)) >= cutoff_ts
            ]
            logger.info(
                f"Ban: found {len(search_matches)} messages for {target_user_id} "
                f"(@{username}) since {after_date}"
            )
        except Exception as exc:
            gaps.append(f'search: {short_reason(exc)}')
            logger.warning(f"Ban: search_user_messages failed for {target_user_id}: {short_reason(exc)}")
    else:
        logger.info(f"Ban: could not resolve user for {target_user_id}; deleting reacted message only")

    seed_msg = _seed_ban_message(channel, ts, message_details or {})
    matches = [seed_msg]
    seen = {_message_key(seed_msg): seed_msg}
    for match in search_matches:
        key = _message_key(match)
        if key not in seen:
            matches.append(match)
            seen[key] = match
        elif not seen[key].get('thread_ts') and match.get('thread_ts'):
            seen[key]['thread_ts'] = match['thread_ts']

    reply_template = reaction_config.get('reply_message')
    deleted = set()
    parent_deleted = 0
    replies_deleted = 0
    already_absent = 0
    coverage = {}

    def all_matches():
        # Remove the reacted and indexed messages first; history scans can take
        # longer, so they must not delay the initial cleanup.
        yield from matches
        try:
            yield from slack.recent_user_messages(
                target_user_id, cutoff_ts, gaps=gaps, coverage=coverage,
            )
        except Exception as exc:
            gaps.append(f'history: {short_reason(exc)}')
            logger.warning(f'Ban: recent history scan failed: {short_reason(exc)}')

    for msg in all_matches():
        msg_channel = (msg.get('channel') or {}).get('id')
        msg_ts = msg.get('ts')
        if not msg_channel or not msg_ts:
            continue
        if (msg_channel, msg_ts) in deleted:
            continue

        thread_ts = msg.get('thread_ts')
        is_parent = (not thread_ts) or (thread_ts == msg_ts)

        if is_parent:
            try:
                replies = slack.get_thread_replies(msg_channel, msg_ts)
            except Exception as exc:
                failures.append(f'thread {msg_channel} {msg_ts}: {short_reason(exc)}')
                logger.warning(f'Ban: thread read failed: {short_reason(exc)}')
                continue
            thread_failed = False
            for reply in replies:
                reply_ts = reply['ts']
                reply_user = reply.get('user')
                key = (msg_channel, reply_ts)
                if key in deleted:
                    continue

                if reply_user and reply_user != target_user_id and reply_template:
                    notification = _format_reply_notification(
                        reply_template, reply_user, msg_channel,
                        reply.get('text', '')
                    )
                    try:
                        slack.send_dm(reply_user, notification)
                    except Exception as exc:
                        logger.warning(f'Ban: reply notification failed: {exc}')

                outcome, reason = _delete_outcome(msg_channel, reply_ts, thread_ts=msg_ts)
                if outcome == FAILED:
                    failures.append(f'delete {msg_channel} {reply_ts}: {reason}')
                    thread_failed = True
                    continue
                deleted.add(key)
                if outcome == DELETED:
                    replies_deleted += 1
                else:
                    already_absent += 1
            if thread_failed:
                continue  # Keep the root discoverable until every reply is removed.

        key = (msg_channel, msg_ts)
        if key in deleted:
            continue
        outcome, reason = _delete_outcome(msg_channel, msg_ts, thread_ts=thread_ts)
        if outcome == FAILED:
            failures.append(f'delete {msg_channel} {msg_ts}: {reason}')
            continue
        deleted.add(key)
        if outcome == DELETED:
            parent_deleted += 1
        else:
            already_absent += 1

    # Transient discovery or delete failures (429/5xx/network/unknown) keep the
    # bounded Lambda async retry; known permission gaps cannot be fixed by one.
    retryable = [f for f in failures + gaps if not is_permanent_error(f)]
    if retryable:
        status = 'INCOMPLETE — automatic retry scheduled'
    elif failures or gaps:
        status = 'INCOMPLETE — manual check needed'
    else:
        status = 'completed'
    details = '\n'.join(f'• {item}' for item in (failures + gaps)[:10])

    admin_template = reaction_config.get('admin_message')
    if admin_template and moderator:
        admin_url = (config.get('workspace') or {}).get('admin_users_url', '')
        summary = _format_admin_summary(
            admin_template, target_user_id, user_info,
            parent_deleted, replies_deleted, admin_url,
            status=status, already_absent=already_absent,
        )
        if details:
            summary += '\n*Not covered:*\n' + details
        if coverage.get('search_only_channels'):
            summary += (
                f"\n_History sweep: {coverage['history_channels']} channels; "
                f"{coverage['search_only_channels']} channels without the bot rely on search._"
            )
        blocks = _build_admin_summary_blocks(summary, target_user_id, admin_url)
        if not FAKE_DELETE:
            connections = _format_ban_connections(ban_connections(channel, ts, target_user_id))
            summary += '\n\n' + connections
            blocks.append({'type': 'section', 'text': {'type': 'mrkdwn', 'text': connections}})
        slack.send_dm_blocks(moderator, summary, blocks)
        slack.send_dm(moderator, target_user_id)

    logger.info(
        f'BAN_CLEANUP_RESULT user={target_user_id} deleted={parent_deleted} '
        f'replies={replies_deleted} already_absent={already_absent} '
        f'failures={len(failures)} retryable={len(retryable)} gaps={len(gaps)} '
        + json.dumps({'failures': failures, 'gaps': gaps, 'coverage': coverage})
    )
    if retryable:
        raise RuntimeError('Ban cleanup incomplete: ' + ', '.join(retryable))


action_handlers = {
    'SLACK_POST': handle_slack_post,
    'DELETE_MESSAGE': handle_delete_message,
    'ASK_AI': handle_ask_ai,
    'FAQ_ASSISTANT': handle_faq_assistant_reaction,
    'REMOVE_BROADCAST': handle_remove_broadcast,
    'REPOST_TO_THREAD_AND_DELETE': handle_repost_to_thread_and_delete,
    'BAN_USER': handle_ban_user,
}


def process_reaction(body, event):
    reaction = event['reaction']

    if reaction not in reaction_configs:
        logger.info(f"no reaction config for {reaction}")
        return

    reaction_config = reaction_configs[reaction]

    # Support both single type and list of types (multiple handlers)
    action_types = reaction_config.get('types') or [reaction_config.get('type')]
    
    if not action_types or not any(action_types):
        logger.info(f"no action type configured for {reaction}")
        return
    
    # Execute all handlers in sequence
    for action_type in action_types:
        if not action_type:
            continue
        
        action_handler = action_handlers.get(action_type)
        
        if action_handler:
            token = slack.deletion_context.set({
                **event, 'audit_admins': config.get('admins', []),
                'audit_channels': config.get('channels', {}),
            })
            try:
                action_handler(event, reaction_config)
            finally:
                slack.deletion_context.reset(token)
        else:
            logger.info(f"no handler for {action_type}")


# Slack event_ids handled by this warm container. Lambda retries async
# invocations (and Slack may redeliver), so the same event can arrive twice;
# answering or alerting twice for one message is noise.
_seen_event_ids = {}
SEEN_EVENT_TTL_SECONDS = 6 * 3600


def is_duplicate_event(body):
    event_id = body.get('event_id')
    if not event_id:
        return False
    now = time.monotonic()
    for key, seen_at in list(_seen_event_ids.items()):
        if now - seen_at > SEEN_EVENT_TTL_SECONDS:
            del _seen_event_ids[key]
    if event_id in _seen_event_ids:
        return True
    _seen_event_ids[event_id] = now
    return False


def _run_event(body):
    print(json.dumps(body))
    if is_duplicate_event(body):
        logger.info(f"duplicate Slack event ignored: {body.get('event_id')}")
        return
    event = body['event']
    event_type = event.get('type')

    if event_type == 'app_mention':
        handle_app_mention(
            event, team_id=body.get('team_id'), api_app_id=body.get('api_app_id'),
            authorizations=body.get('authorizations'),
        )
        return

    if event_type == 'reaction_added':
        logger.info(f'reaction: {event["reaction"]}')
        process_reaction(body, event)
        return

    logger.info(f'unsupported event type: {event_type}')


def run(body):
    try:
        return _run_event(body)
    except Exception:
        # Async Lambda retries must be allowed to finish a partially failed action.
        _seen_event_ids.pop(body.get('event_id'), None)
        raise


def lambda_handler(event, context):
    run(event)
    return {
        'statusCode': 200,
        'body': "done"
    }
