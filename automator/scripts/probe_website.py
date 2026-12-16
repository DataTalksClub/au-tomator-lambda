"""Check Lambda sources, course answers and CloudWatch without posting to Slack."""
import base64
import hashlib
import io
import os
from datetime import datetime, timedelta, UTC
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import boto3
import requests


def check_logs(start):
    logs = boto3.client('logs').get_paginator('filter_log_events')
    failures = 0
    for marker in ('CMP_CONTEXT_FAILED', 'WEBSITE_CONTEXT_FAILED', 'WEBSITE_CONTEXT_LOADED',
                   'FAQ_ASSISTANT_UNAVAILABLE'):
        times = []
        for page in logs.paginate(logGroupName='/aws/lambda/automator-process-reaction',
                                  startTime=int(start.timestamp() * 1000),
                                  filterPattern=f'"{marker}"'):
            for event in page['events']:
                times.append(datetime.fromtimestamp(event['timestamp'] / 1000, UTC))
                if marker == 'CMP_CONTEXT_FAILED':
                    for slug in ('machine-learning-zoomcamp', 'production-ai-agents-generative-media'):
                        if f'course={slug} reason=ValueError' in event['message']:
                            print(slug, 'ValueError UTC', times[-1], flush=True)
        recent = sum(t >= deployed for t in times)
        print(marker, 'total', len(times), 'last UTC', max(times, default=None),
              'since deployment', recent, flush=True)
        if marker != 'WEBSITE_CONTEXT_LOADED':
            failures += recent
    return failures


function = boto3.client('lambda').get_function(FunctionName='automator-process-reaction')
config = function['Configuration']
deployed = datetime.fromisoformat(config['LastModified'])
print('Deployment UTC', deployed, flush=True)
env = config['Environment']['Variables']
if any(key.startswith('CMP_') for key in env):
    raise RuntimeError('Legacy settings still present')
# Do not expose the signed URL or any Lambda secrets in CI logs.
try:
    response = requests.get(function['Code']['Location'], timeout=30)
    response.raise_for_status()
except requests.RequestException:
    raise RuntimeError('Could not read the deployed package') from None
if base64.b64encode(hashlib.sha256(response.content).digest()).decode() != config['CodeSha256']:
    raise RuntimeError('Deployment digest mismatch')
with ZipFile(io.BytesIO(response.content)) as package:
    for source in Path('src').iterdir():
        if source.suffix in ('.py', '.yaml') and source.read_bytes() != package.read(source.name):
            raise RuntimeError(f'Deployed file differs from main: {source.name}')
print('Deployed sources and config match checkout', flush=True)
for key in ('FAQ_ASSISTANT_URL', 'FAQ_ASSISTANT_SHARED_SECRET'):
    os.environ[key] = env[key]
os.environ['CONFIG_FILE'] = 'src/config.yaml'
import lambda_function as bot

failed = False
for channel in ('C0288NJ5XSA', 'C0CEG1BUDKL'):
    with patch.object(bot.slack, 'post_message_to_thread') as reply, \
            patch.object(bot.slack, 'post_private_message') as alert:
        bot.lambda_handler({'event': {'type': 'app_mention', 'channel': channel,
                            'text': '<@UBOT> When is the Homework 1 deadline for the 2026 cohort?',
                            'ts': '1700000000.000100', 'user': 'UPROBE'}}, None)
        course = bot.course_for_channel(channel)
        cohort = bot.config['website']['courses'][course]
        text = reply.call_args.args[2] if reply.called else ''
        cited = f'https://datatalks.club/courses/{cohort}' in text
        print(course, 'website citation', cited, 'alerts', alert.call_count, flush=True)
        failed |= not cited or alert.called or reply.call_count != 1
if check_logs(min(deployed, datetime.now(UTC) - timedelta(days=1))) or failed:
    raise SystemExit('Course probe or production log check failed')
