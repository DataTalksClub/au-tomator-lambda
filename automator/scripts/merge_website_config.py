"""Retire the old Lambda settings without touching other application secrets."""
import json
import sys


def main():
    environment = json.load(sys.stdin)
    for name in ('CMP_CONTEXT_ENABLED', 'CMP_BOT_READ_TOKEN', 'CMP_SLACK_TEAM_ID'):
        environment['Variables'].pop(name, None)
    json.dump(environment, sys.stdout)


if __name__ == '__main__':
    main()
