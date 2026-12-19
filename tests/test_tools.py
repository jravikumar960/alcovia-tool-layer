import json
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient

import app as service

class ToolLayerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old_data,self.old_log=service.DATA,service.LOG
        service.DATA=Path(self.tmp.name)/"data"
        service.DATA.mkdir()
        source=Path(__file__).resolve().parents[1]/"data"/"original"
        for p in source.glob("*.json"):
            (service.DATA/p.name).write_text(p.read_text(encoding="utf-8"),encoding="utf-8")
        service.LOG=Path(self.tmp.name)/"actions_log.jsonl"
        service.LOG.write_text("",encoding="utf-8")
        self.client=TestClient(service.app)

    def tearDown(self):
        self.client.close()
        service.DATA,service.LOG=self.old_data,self.old_log
        self.tmp.cleanup()

    def call(self,name,caller,role,args):
        return self.client.post(f"/tools/{name}",json={"caller_id":caller,"role":role,"args":args})

    def test_tools_catalog_has_eight_tools(self):
        r=self.client.get("/tools")
        self.assertEqual(r.status_code,200)
        self.assertEqual(len(r.json()["tools"]),8)

    def test_unknown_tool_is_not_found(self):
        r=self.call("missing","ST001","teen",{})
        self.assertEqual(r.json()["error"]["code"],"not_found")

    def test_unknown_student_is_not_found(self):
        r=self.call("get_roadmap","ST001","teen",{"student_id":"ST999"})
        self.assertEqual(r.json()["error"]["code"],"not_found")

    def test_teen_sees_self(self):
        d=self.call("list_students","ST001","teen",{}).json()["data"]["students"]
        self.assertEqual([x["student_id"] for x in d],["ST001"])

    def test_teen_cannot_list_other_student(self):
        r=self.call("get_roadmap","ST001","teen",{"student_id":"ST002"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_parent_sees_linked_student(self):
        d=self.call("list_students","P004","parent",{}).json()["data"]["students"]
        self.assertEqual({x["student_id"] for x in d},{"ST005","ST006"})

    def test_parent_cannot_access_unlinked_student(self):
        r=self.call("get_progress","P004","parent",{"student_id":"ST001"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_second_parent_link_is_honoured(self):
        d=self.call("list_students","P007","parent",{}).json()["data"]["students"]
        self.assertEqual(d[0]["student_id"],"ST008")

    def test_coach_sees_assigned_students(self):
        d=self.call("list_students","C01","coach",{}).json()["data"]["students"]
        self.assertEqual(len(d),5)

    def test_coach_cannot_access_unassigned_student(self):
        r=self.call("get_roadmap","C01","coach",{"student_id":"ST003"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_unknown_parent_is_forbidden(self):
        r=self.call("list_students","P999","parent",{})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_unknown_coach_is_forbidden(self):
        r=self.call("list_students","C99","coach",{})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_invalid_role_is_forbidden(self):
        r=self.call("list_students","ST001","admin",{})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_name_filter_is_case_insensitive(self):
        d=self.call("list_students","P001","parent",{"name":"ISHAAN"}).json()["data"]["students"]
        self.assertEqual(len(d),1)

    def test_name_filter_does_not_expand_scope(self):
        d=self.call("list_students","P001","parent",{"name":"a"}).json()["data"]["students"]
        self.assertTrue(all(x["student_id"]=="ST001" for x in d))

    def test_blank_name_is_invalid(self):
        r=self.call("list_students","P001","parent",{"name":" "})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_list_students_does_not_leak_phone(self):
        d=self.call("list_students","P001","parent",{}).json()["data"]["students"][0]
        self.assertNotIn("phone",d)

    def test_roadmap_matches_sample(self):
        d=self.call("get_roadmap","ST001","teen",{"student_id":"ST001"}).json()["data"]
        self.assertEqual(d["student_id"],"ST001")
        self.assertEqual(len(d["goals"]),2)

    def test_missing_roadmap_is_not_found(self):
        (service.DATA/"roadmaps.json").write_text("[]")
        r=self.call("get_roadmap","ST001","teen",{"student_id":"ST001"})
        self.assertEqual(r.json()["error"]["code"],"not_found")

    def test_upcoming_sessions_are_sorted(self):
        d=self.call("list_sessions","ST001","teen",{"student_id":"ST001","status":"upcoming"}).json()["data"]["sessions"]
        self.assertEqual([x["session_id"] for x in d],["S001","S016"])

    def test_upcoming_excludes_cancelled(self):
        d=self.call("list_sessions","ST004","teen",{"student_id":"ST004","status":"upcoming"}).json()["data"]["sessions"]
        self.assertNotIn("S009",[x["session_id"] for x in d])

    def test_past_uses_dataset_clock_not_status(self):
        d=self.call("list_sessions","ST002","teen",{"student_id":"ST002","status":"past"}).json()["data"]["sessions"]
        self.assertIn("S006",[x["session_id"] for x in d])

    def test_session_results_never_expose_internal_notes(self):
        d=self.call("list_sessions","ST003","teen",{"student_id":"ST003","status":"past"}).json()["data"]["sessions"]
        self.assertTrue(all("internal_note" not in x for x in d))
        self.assertNotIn("SYSTEM NOTE",json.dumps(d))

    def test_family_summary_is_used(self):
        d=self.call("list_sessions","ST001","teen",{"student_id":"ST001","status":"past"}).json()["data"]["sessions"]
        s=next(x for x in d if x["session_id"]=="S013")
        self.assertEqual(s["summary"],"Worked on the project plan and next milestones.")

    def test_invalid_session_filter(self):
        r=self.call("list_sessions","ST001","teen",{"student_id":"ST001","status":"all"})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_progress_sample_range(self):
        d=self.call("get_progress","P012","parent",{"student_id":"ST012","from":"2026-11-01","to":"2026-12-21"}).json()["data"]["entries"]
        self.assertEqual([x["log_id"] for x in d],["L045","L046","L047","L048"])

    def test_progress_accepts_source_slash_date(self):
        d=self.call("get_progress","ST002","teen",{"student_id":"ST002"}).json()["data"]["entries"]
        self.assertTrue(any(x["date"]=="2026-12-17" for x in d))

    def test_progress_excludes_mismatched_case_student_id(self):
        d=self.call("get_progress","ST003","teen",{"student_id":"ST003"}).json()["data"]["entries"]
        self.assertNotIn("L010",[x["log_id"] for x in d])

    def test_progress_rejects_reversed_range(self):
        r=self.call("get_progress","ST001","teen",{"student_id":"ST001","from":"2026-12-01","to":"2026-11-01"})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_progress_date_is_inclusive(self):
        d=self.call("get_progress","ST012","teen",{"student_id":"ST012","from":"2026-12-17","to":"2026-12-17"}).json()["data"]["entries"]
        self.assertEqual([x["log_id"] for x in d],["L048"])

    def test_progress_hides_other_students(self):
        r=self.call("get_progress","ST001","teen",{"student_id":"ST002"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_faq_search_finds_session_duration(self):
        d=self.call("search_faqs","ST004","teen",{"query":"how long is a mentor session"}).json()["data"]["results"]
        self.assertEqual(d[0]["faq_id"],"F004")

    def test_internal_faqs_hidden_from_teens(self):
        d=self.call("search_faqs","ST001","teen",{"query":"retention discount"}).json()["data"]["results"]
        self.assertNotIn("F020",[item["faq_id"] for item in d])
        self.assertTrue(all(item["faq_id"] != "F021" for item in d))

    def test_internal_faqs_available_to_coach(self):
        d=self.call("search_faqs","C01","coach",{"query":"retention discount"}).json()["data"]["results"]
        self.assertEqual(d[0]["faq_id"],"F020")

    def test_faq_requires_known_identity(self):
        r=self.call("search_faqs","P999","parent",{"query":"refund"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_faq_blank_query_is_invalid(self):
        r=self.call("search_faqs","ST001","teen",{"query":" "})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_reschedule_sample_updates_session(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00+05:30"})
        self.assertTrue(r.json()["ok"])
        d=self.call("list_sessions","ST014","teen",{"student_id":"ST014","status":"upcoming"}).json()["data"]["sessions"]
        self.assertEqual(next(x for x in d if x["session_id"]=="S005")["start"],"2026-12-28T17:30:00+05:30")

    def test_reschedule_requires_authorization(self):
        r=self.call("reschedule_session","ST001","teen",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_reschedule_unknown_id_is_not_found(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"NOPE","new_datetime":"2026-12-28T17:30:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"not_found")

    def test_duplicate_session_id_requires_clarification(self):
        r=self.call("reschedule_session","P012","parent",{"session_id":"S057","new_datetime":"2026-12-28T17:30:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"needs_clarification")

    def test_reschedule_rejects_naive_datetime(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00"})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_reschedule_rejects_past_new_time(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-20T17:30:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_reschedule_rejects_less_than_24h_notice(self):
        r=self.call("reschedule_session","P001","parent",{"session_id":"S001","new_datetime":"2026-12-22T09:00:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_reschedule_rejects_winter_break(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-31T17:30:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_reschedule_rejects_overlapping_session(self):
        r=self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-26T18:00:00+05:30"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_reschedule_action_is_logged(self):
        self.call("reschedule_session","P014","parent",{"session_id":"S005","new_datetime":"2026-12-28T17:30:00+05:30"})
        events=[json.loads(x) for x in service.LOG.read_text().splitlines()]
        self.assertEqual(events[0]["action"],"reschedule_session")

    def test_escalation_sample(self):
        r=self.call("escalate_to_coach","P009","parent",{"student_id":"ST009","reason":"mentor_change","summary":"Please review scheduling."})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["data"]["task"]["coach_id"],"C02")

    def test_escalation_rejects_unlinked_parent(self):
        r=self.call("escalate_to_coach","P001","parent",{"student_id":"ST009","reason":"support","summary":"Help"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_escalation_requires_reason(self):
        r=self.call("escalate_to_coach","P009","parent",{"student_id":"ST009","reason":" ","summary":"Help"})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_escalation_logs_action(self):
        self.call("escalate_to_coach","P009","parent",{"student_id":"ST009","reason":"mentor_change","summary":"Help"})
        event=json.loads(service.LOG.read_text().splitlines()[0])
        self.assertEqual(event["action"],"escalate_to_coach")

    def test_feedback_sample(self):
        r=self.call("log_feedback","ST010","teen",{"student_id":"ST010","text":"Workshop moved too quickly."})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["data"]["feedback"]["student_id"],"ST010")

    def test_feedback_rejects_other_student(self):
        r=self.call("log_feedback","ST010","teen",{"student_id":"ST009","text":"Feedback"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_feedback_rejects_blank_text(self):
        r=self.call("log_feedback","ST010","teen",{"student_id":"ST010","text":" "})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_feedback_is_logged(self):
        self.call("log_feedback","ST010","teen",{"student_id":"ST010","text":"Good workshop"})
        event=json.loads(service.LOG.read_text().splitlines()[0])
        self.assertEqual(event["action"],"log_feedback")

    def test_actions_do_not_send_or_notify(self):
        self.call("log_feedback","ST010","teen",{"student_id":"ST010","text":"hello"})
        event=json.loads(service.LOG.read_text().splitlines()[0])
        self.assertNotIn("sent",event)
        self.assertNotIn("notification",event)

    def test_reset_clears_log_and_restores_data(self):
        self.call("log_feedback","ST010","teen",{"student_id":"ST010","text":"hello"})
        r=self.client.post("/reset")
        self.assertTrue(r.json()["data"]["reset"])
        self.assertEqual(service.LOG.read_text(),"")
        self.assertEqual(json.loads((service.DATA/"sessions.json").read_text())[4]["start"],"2026-12-29T16:30:00+05:30")

    def test_request_rejects_extra_top_level_field(self):
        r=self.client.post("/tools/list_students",json={"caller_id":"ST001","role":"teen","args":{},"admin":True})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_request_rejects_extra_tool_argument(self):
        r=self.call("get_roadmap","ST001","teen",{"student_id":"ST001","include_private":True})
        self.assertEqual(r.json()["error"]["code"],"invalid_request")

    def test_empty_args_default_for_optional_list_students(self):
        self.assertTrue(self.call("list_students","P001","parent",{}).json()["ok"])

    def test_no_roadmap_cross_student_leak(self):
        r=self.call("get_roadmap","P001","parent",{"student_id":"ST002"})
        self.assertEqual(r.json()["error"]["code"],"forbidden")

    def test_session_s057_duplicate_is_not_silently_overwritten(self):
        matches=[s for s in json.loads((service.DATA/"sessions.json").read_text()) if s["session_id"]=="S057"]
        self.assertEqual(len(matches),2)

    def test_date_parser_normalizes_slash_dates(self):
        self.assertEqual(service.normalize_date("17/12/2026"),"2026-12-17")

if __name__=="__main__":
    unittest.main()
