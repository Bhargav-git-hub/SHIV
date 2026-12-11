import os as _os, tempfile as _tempfile  # every test run uses a throwaway runtime, even run alone
import sys as _sys
if not hasattr(_sys, "_shiv_test_home"):  # one fresh runtime per interpreter; nothing inherited can preset it
    _sys._shiv_test_home = _tempfile.mkdtemp(prefix="shiv-test-home-")
_os.environ["SHIV_HOME"] = _sys._shiv_test_home
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shiv import tools


class GateFor(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        # a local list that tries to drop write words must not weaken the gate
        (Path(self.home.name) / "tool_policy.json").write_text(
            json.dumps({"hardware": ["*benchtool*exec*"], "gated_verbs": ["send"]}))
        self.patch = mock.patch.object(tools, "SHIV_HOME", Path(self.home.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.home.cleanup()

    def test_real_names(self):
        cases = {
            # reads run on their own
            "jira_search": "auto", "outlook_get_message": "auto", "getJiraIssue": "auto",
            "searchJiraIssuesUsingJql": "auto", "executeRead": "auto", "teams_list_chats": "auto",
            "guide": "auto", "p4_diff_paths": "auto", "plan_inspect_workbook": "auto",
            "atlassianUserInfo": "auto", "plan_patch_values": "owner", "jira_clone_issue": "owner",
            "plan_grant_read_access": "owner", "plan_revoke_read_access": "owner",
            # writes need the owner, snake_case or camelCase, listed verb or not
            "teams_send_chat_message": "owner", "createJiraIssue": "owner", "editJiraIssue": "owner",
            "transitionJiraIssue": "owner", "addCommentToJiraIssue": "owner", "executeWrite": "owner",
            "plan_grant_access": "owner", "jira_log_work": "owner", "sharepoint_copy_item": "owner",
            "outlook_accept_event": "owner", "slack_add_reaction": "owner", "git push": "owner",
            "outlook_mark_message_read": "owner", "slack_add_list_record": "owner",
            # hardware patterns win even with a read word
            "benchtool exec --list-targets": "owner",
        }
        got = {name: tools.gate_for(name) for name in cases}
        self.assertEqual(got, cases)


if __name__ == "__main__":
    unittest.main()
