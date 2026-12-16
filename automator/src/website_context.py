"""Read the DTC website's public cohort calendar for course questions."""
import json
import re
import time
from datetime import UTC, datetime

import requests
from icalendar import Calendar

from logs import logger

ALERT_COOLDOWN_SECONDS = 3600
_recent_alerts = {}


def parse_calendar(body, course, url):
    calendar = Calendar.from_ical(body)
    name = str(calendar['X-WR-CALNAME'])
    title = name.removesuffix(' deadlines')
    if calendar.name != 'VCALENDAR' or title == name or not 0 < len(title) <= 300:
        raise ValueError('Invalid cohort calendar')
    homework = {}
    projects = {}
    for event in calendar.walk('VEVENT'):
        source = str(event['URL'])
        match = re.fullmatch(re.escape(url) + r'/(homework|project)/([a-zA-Z0-9_-]+)', source)
        if not match or len(source) > 300:
            raise ValueError('Invalid assignment source')
        kind, slug = match.groups()
        summary = str(event['SUMMARY'])
        due = event.decoded('DTSTART')
        if not isinstance(due, datetime) or due.tzinfo is None:
            raise ValueError('Missing deadline timezone')
        if kind == 'homework':
            suffix, field = ' deadline', 'due_date'
            items = homework
        else:
            items = projects
            if summary.endswith(' peer review deadline'):
                suffix, field = ' peer review deadline', 'peer_review_due_date'
            else:
                suffix, field = ' submission deadline', 'submission_due_date'
        prefix = title + ': '
        label = summary.removeprefix(prefix).removesuffix(suffix)
        if not summary.startswith(prefix) or not summary.endswith(suffix) or not 0 < len(label) <= 300:
            raise ValueError('Invalid assignment title')
        item = items.setdefault(slug, dict(slug=slug, title=label, source_url=source,
                                           starts_at=None, state='deadline published'))
        if item['title'] != label or field in item:
            raise ValueError('Conflicting calendar events')
        item[field] = due.astimezone(UTC).isoformat()
        if len(items) > 100:
            raise ValueError('Too many assignments')
    if not homework and not projects:
        raise ValueError('No published deadlines')
    for project in projects.values():
        # A published deadline says nothing about whether reviews were assigned.
        project.update(peer_review_open=None, assignments_created=None, peer_review_opens_at=None)
        project.setdefault('submission_due_date', None)
        project.setdefault('peer_review_due_date', None)
    state = dict(schema_version=2, fetched_at=datetime.now(UTC).isoformat(),
                 course=dict(slug=course, title=title, source_url=url, starts_at=None,
                             start_date=None, end_date=None, finished=None),
                 homeworks=list(homework.values()), projects=list(projects.values()))
    if len(json.dumps(state)) > 65536:
        raise ValueError('Snapshot too large')
    return state


def fetch_state(course, cohort):
    if not re.fullmatch(r'[a-z0-9-]+/20[0-9]{2}', cohort):
        raise ValueError('Invalid website cohort')
    url = f'https://datatalks.club/courses/{cohort}'
    deadline = time.monotonic() + 7
    with requests.get(url + '/calendar.ics', timeout=(2, 5),
                      allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise requests.HTTPError(response=response)
        body = bytearray()
        for chunk in response.iter_content(8192):
            if time.monotonic() > deadline:
                raise requests.Timeout()
            body.extend(chunk)
            if len(body) > 65536:
                raise ValueError('Calendar too large')
    return parse_calendar(bytes(body), course, url)


def alert(slack, admins, course, reason):
    # Never log exception text, response bodies, credentials, or student data.
    message = f'WEBSITE_CONTEXT_FAILED: course={course} reason={reason}; FAQ fallback used.'
    logger.error(message)
    now = time.monotonic()
    last = _recent_alerts.get((course, reason))
    if last is not None and now - last < ALERT_COOLDOWN_SECONDS:
        logger.info('WEBSITE_ALERT_SUPPRESSED: duplicate within cooldown')
        return
    _recent_alerts[(course, reason)] = now
    for admin in admins:
        try:
            slack.post_private_message(admin, message)
        except Exception:
            logger.error('WEBSITE_ALERT_DELIVERY_FAILED')


def enrich(payload, config, slack):
    course = payload.get('course')
    if not course:
        return payload
    cohort = config.get('website', {}).get('courses', {}).get(course)
    try:
        if cohort:
            state = fetch_state(course, cohort)
            logger.info(f'WEBSITE_CONTEXT_LOADED: course={course} cohort={cohort}')
            return {**payload, 'course_state': state}
        reason = 'unmapped_course'
    except requests.HTTPError as exc:
        reason = f'HTTP_{exc.response.status_code}'
    except Exception as exc:
        reason = type(exc).__name__
    alert(slack, config.get('admins', []), course, reason)
    return payload
