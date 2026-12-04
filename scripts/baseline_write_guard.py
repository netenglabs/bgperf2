#!/usr/bin/env python3
'''PreToolUse guard: a type-baseline rewrite must be announced.

`.basedpyright/baseline.json` grandfathers type diagnostics, and
`tests/test_types.py` holds it to only shrinking. The one way to *add* entries
is to rewrite it: `basedpyright --writebaseline`, or
`tests/test_types.py --write-baseline`. A bare check run can only remove
entries for fixed diagnostics, so it is left alone.

The rule is deliberately textual: a Bash command that carries either flag is
denied unless the command also carries `ALLOW_BASELINE_WRITE=1`. Two rounds of
review found that parsing out "the program actually run" leaks: wrappers
(`env -u`, `timeout`, `bash -c`, `$(...)`), line continuations, and quoted
separators each needed another rule. A textual match has none of those gaps.
The variable anywhere in the command is the announcement this hook exists to
put in the transcript, and the baseline diff is then reviewed like any other
change.

The cost is an occasional denial of a command that only mentions a flag, such
as a commit message citing it without the variable or a grep for it. The
denial says how to proceed. `tests/test_types.py --write-baseline` also
refuses without the variable, so this hook is the early, explained refusal and
the one that covers basedpyright itself. Input this script cannot read is let
through: the suite still refuses a baseline holding fixed diagnostics.
'''
import json
import re
import sys

FLAG = re.compile(r'--write-?baseline\b')
# A whole word, so `ALLOW_BASELINE_WRITE=10` does not count. It is still
# textual: `echo ALLOW_BASELINE_WRITE=1; basedpyright --writebaseline` passes.
# That is accepted, since the variable then stands in the transcript anyway.
ANNOUNCED = re.compile(
    r'''(^|[\s;&|('"])ALLOW_BASELINE_WRITE=(['"]?)1\2(?=[\s;&|)'"]|$)''')
REASON = (
    'This command carries --writebaseline or --write-baseline, which rewrite '
    '.basedpyright/baseline.json and can grandfather new type diagnostics. Fix '
    'the diagnostic instead if you can. If the rewrite is deliberate, run '
    '`ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py '
    '--write-baseline` and review the baseline diff before committing. If the '
    'command only mentions the flag (a commit message, a search), include '
    'ALLOW_BASELINE_WRITE=1 in it too, or reword the mention.')


def decision(payload):
    '''The hook output for one PreToolUse payload, or None to allow.'''
    tool_input = payload.get('tool_input')
    if not isinstance(tool_input, dict):
        return None
    command = tool_input.get('command')
    if not isinstance(command, str):
        return None
    if FLAG.search(command) and not ANNOUNCED.search(command):
        return {'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny',
            'permissionDecisionReason': REASON}}
    return None


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    out = decision(payload)
    if out is not None:
        print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
