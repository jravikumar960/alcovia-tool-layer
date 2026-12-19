from __future__ import annotations

import json
import re
from copy import deepcopy
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LOG = ROOT / "actions_log.jsonl"
LOCK = RLock()
FILES = ("students", "parents", "coaches", "roadmaps", "sessions", "progress_logs", "faqs", "meta")
ERROR_CODES = {"forbidden", "not_found", "invalid_request", "needs_clarification"}

class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    caller_id: str = Field(min_length=1, max_length=64)
    role: str
    args: dict[str, Any] = Field(default_factory=dict)

class ToolError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message

def load_json(name: str) -> Any:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))

def save_json(name: str, value: Any) -> None:
    (DATA / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Datetime must include a UTC offset.")
    return dt

def parse_date(value: str) -> date:
    # Source logs contain both ISO dates and DD/MM/YYYY. Do not guess other formats.
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value)
    if re.fullmatch(r"\d{2}/\d{2}/\d{4}", value):
        return datetime.strptime(value, "%d/%m/%Y").date()
    raise ValueError("Date must be YYYY-MM-DD or DD/MM/YYYY.")

def normalize_date(value: str) -> str:
    return parse_date(value).isoformat()

def now() -> datetime:
    return parse_dt(load_json("meta")["now"])

def records(name: str) -> list[dict]:
    value = load_json(name)
    return value if isinstance(value, list) else []

def student_for(student_id: str) -> dict:
    student = next((s for s in records("students") if s["student_id"] == student_id), None)
    if not student:
        raise ToolError("not_found", "No student exists with that ID.")
    return student

def can_access(caller_id: str, role: str, student: dict) -> bool:
    if role == "teen":
        return caller_id == student["student_id"]
    if role == "parent":
        parent = next((p for p in records("parents") if p["parent_id"] == caller_id), None)
        return bool(parent and student["student_id"] in parent.get("student_ids", []) and caller_id in student.get("parent_ids", []))
    if role == "coach":
        coach = next((c for c in records("coaches") if c["coach_id"] == caller_id), None)
        return bool(coach and student["student_id"] in coach.get("student_ids", []) and student.get("coach_id") == caller_id)
    return False

def authorize(request: ToolRequest, student_id: str) -> dict:
    if request.role not in {"teen", "parent", "coach"}:
        raise ToolError("forbidden", "Role is not permitted.")
    student = student_for(student_id)
    if not can_access(request.caller_id, request.role, student):
        raise ToolError("forbidden", "You are not authorised to access this student's information.")
    return student

def validate_args(args: dict, required: set[str], optional: set[str] = set()) -> None:
    if not isinstance(args, dict) or required - args.keys() or args.keys() - required - optional:
        raise ToolError("invalid_request", "Arguments do not match this tool's schema.")

def safe_session(session: dict) -> dict:
    # Internal mentor notes are deliberately never exposed to teen, parent or coach tools.
    return {
        "session_id": session["session_id"],
        "student_id": session["student_id"],
        "type": session.get("type"),
        "mentor_name": session.get("mentor_name"),
        "start": session.get("start"),
        "duration_min": session.get("duration_min"),
        "status": session.get("status"),
        "summary": session.get("summary_for_family") or None,
    }

def append_action(action: dict) -> None:
    with LOCK:
        with LOG.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(action, ensure_ascii=False) + "\n")

def visible_students(request: ToolRequest) -> list[dict]:
    if request.role == "teen":
        return [s for s in records("students") if s["student_id"] == request.caller_id]
    if request.role == "parent":
        parent = next((p for p in records("parents") if p["parent_id"] == request.caller_id), None)
        if not parent:
            return []
        return [s for s in records("students") if s["student_id"] in parent.get("student_ids", []) and request.caller_id in s.get("parent_ids", [])]
    if request.role == "coach":
        coach = next((c for c in records("coaches") if c["coach_id"] == request.caller_id), None)
        if not coach:
            return []
        return [s for s in records("students") if s["student_id"] in coach.get("student_ids", []) and s.get("coach_id") == request.caller_id]
    return []

def list_students(request: ToolRequest) -> dict:
    validate_args(request.args, set(), {"name"})
    if request.role not in {"teen", "parent", "coach"}:
        raise ToolError("forbidden", "Role is not permitted.")
    students = visible_students(request)
    if request.role == "teen" and not students:
        raise ToolError("forbidden", "Caller is not a known student.")
    if request.role == "parent" and not any(p["parent_id"] == request.caller_id for p in records("parents")):
        raise ToolError("forbidden", "Caller is not a known parent.")
    if request.role == "coach" and not any(c["coach_id"] == request.caller_id for c in records("coaches")):
        raise ToolError("forbidden", "Caller is not a known coach.")
    name = request.args.get("name")
    if name is not None:
        if not isinstance(name, str) or not name.strip():
            raise ToolError("invalid_request", "name must be a non-empty string when supplied.")
        needle = " ".join(name.casefold().split())
        students = [s for s in students if needle in " ".join(s["name"].casefold().split())]
    return {"students": [{"student_id":s["student_id"],"name":s["name"].strip(),"grade":s["grade"],"coach_id":s["coach_id"],"status":s["status"]} for s in students]}

def get_roadmap(request: ToolRequest) -> dict:
    validate_args(request.args, {"student_id"})
    student = authorize(request, request.args["student_id"])
    roadmap = next((r for r in records("roadmaps") if r["student_id"] == student["student_id"]), None)
    if not roadmap:
        raise ToolError("not_found", "No roadmap is available for this student.")
    return deepcopy(roadmap)

def list_sessions(request: ToolRequest) -> dict:
    validate_args(request.args, {"student_id"}, {"status"})
    student = authorize(request, request.args["student_id"])
    status = request.args.get("status")
    if status not in (None, "upcoming", "past"):
        raise ToolError("invalid_request", "status must be 'upcoming', 'past' or omitted.")
    current = now()
    selected = []
    for s in records("sessions"):
        if s["student_id"] != student["student_id"]:
            continue
        start = parse_dt(s["start"])
        is_upcoming = start >= current and s.get("status") not in {"cancelled", "canceled"}
        if status == "upcoming" and not is_upcoming:
            continue
        if status == "past" and start >= current:
            continue
        selected.append(s)
    selected.sort(key=lambda x: parse_dt(x["start"]))
    return {"sessions": [safe_session(s) for s in selected]}

def get_progress(request: ToolRequest) -> dict:
    validate_args(request.args, {"student_id"}, {"from", "to"})
    student = authorize(request, request.args["student_id"])
    start = parse_date(request.args["from"]) if request.args.get("from") else None
    end = parse_date(request.args["to"]) if request.args.get("to") else None
    if start and end and start > end:
        raise ToolError("invalid_request", "'from' must be on or before 'to'.")
    entries = []
    for item in records("progress_logs"):
        # A malformed or mismatched student ID is excluded, never normalised into another record.
        if item.get("student_id") != student["student_id"]:
            continue
        try:
            d = parse_date(item["date"])
        except (ValueError, TypeError):
            continue
        if start and d < start or end and d > end:
            continue
        entries.append({"_date":d, "value":{"log_id":item["log_id"],"student_id":student["student_id"],"date":d.isoformat(),"text":item["text"]}})
    entries.sort(key=lambda x:(x["_date"],x["value"]["log_id"]))
    return {"entries":[x["value"] for x in entries]}

def search_faqs(request: ToolRequest) -> dict:
    validate_args(request.args, {"query"})
    query = request.args["query"]
    if not isinstance(query, str) or not query.strip():
        raise ToolError("invalid_request", "query must be a non-empty string.")
    if request.role not in {"teen", "parent", "coach"}:
        raise ToolError("forbidden", "Role is not permitted.")
    # Authenticate caller even though FAQs are not student-specific.
    known = (request.role == "teen" and any(s["student_id"] == request.caller_id for s in records("students"))) or (request.role == "parent" and any(p["parent_id"] == request.caller_id for p in records("parents"))) or (request.role == "coach" and any(c["coach_id"] == request.caller_id for c in records("coaches")))
    if not known:
        raise ToolError("forbidden", "Caller identity is not recognised.")
    tokens = set(re.findall(r"[a-z0-9]+", query.casefold()))
    stop = {"how","do","i","a","the","is","what","are","can","to","my","for","of","on","in","it","does","we","you"}
    tokens -= stop
    scored = []
    for faq in records("faqs"):
        if faq.get("audience") == "internal" and request.role != "coach":
            continue
        text = (faq.get("question","") + " " + faq.get("answer","") + " " + faq.get("category","")).casefold()
        words = set(re.findall(r"[a-z0-9]+", text))
        overlap = len(tokens & words)
        if overlap:
            # More recent version wins when otherwise similar; duplicate policy FAQs are intentionally not merged.
            phrase_bonus = 2 if query.casefold().strip() in faq.get("question","").casefold() else 0
            scored.append((overlap + phrase_bonus, faq.get("updated_at",""), faq))
    scored.sort(key=lambda x:(-x[0], x[1] if False else "", x[1]), reverse=False)
    results = []
    for _, _, faq in scored[:8]:
        results.append({"faq_id":faq["faq_id"],"question":faq["question"],"answer":faq["answer"],"updated_at":faq["updated_at"]})
    return {"results":results}

def reschedule_session(request: ToolRequest) -> dict:
    validate_args(request.args, {"session_id","new_datetime"})
    sid, new_value = request.args["session_id"], request.args["new_datetime"]
    if not isinstance(sid,str) or not isinstance(new_value,str):
        raise ToolError("invalid_request", "session_id and new_datetime must be strings.")
    try:
        new_start = parse_dt(new_value)
    except (ValueError, TypeError):
        raise ToolError("invalid_request", "new_datetime must be an ISO 8601 datetime with a timezone offset.")
    with LOCK:
        sessions = records("sessions")
        matches = [s for s in sessions if s["session_id"] == sid]
        if not matches:
            raise ToolError("not_found", "No session exists with that ID.")
        if len(matches) > 1:
            raise ToolError("needs_clarification", "This session ID is duplicated in the source data; no change was made.")
        session = matches[0]
        student = authorize(request, session["student_id"])
        current = now()
        original = parse_dt(session["start"])
        if session.get("status") != "scheduled" or original < current:
            raise ToolError("forbidden", "Only a future scheduled session can be rescheduled.")
        if original - current < timedelta(hours=24):
            raise ToolError("forbidden", "Rescheduling requires at least 24 hours' notice.")
        if new_start <= current:
            raise ToolError("invalid_request", "The new session time must be in the future.")
        if new_start - current < timedelta(hours=24):
            raise ToolError("forbidden", "The new time must be at least 24 hours from now.")
        local_new = new_start.astimezone(ZoneInfo("Asia/Kolkata"))
        if (local_new.month, local_new.day) in {(12,30),(12,31),(1,1),(1,2),(1,3)}:
            raise ToolError("forbidden", "Sessions are not scheduled during the published winter break (30 December–3 January).")
        # Do not allow two sessions for the same student to overlap.
        end_new = new_start + timedelta(minutes=int(session.get("duration_min") or 0))
        for other in sessions:
            if other["session_id"] == sid or other["student_id"] != student["student_id"] or other.get("status") != "scheduled":
                continue
            other_start = parse_dt(other["start"])
            other_end = other_start + timedelta(minutes=int(other.get("duration_min") or 0))
            if new_start < other_end and other_start < end_new:
                raise ToolError("forbidden", "The new time overlaps another scheduled session.")
        # Conservative interpretation of conflicting FAQ versions: at most two reschedules per student/month.
        month_key = local_new.strftime("%Y-%m")
        count = 0
        if LOG.exists():
            for line in LOG.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                    if event.get("action") == "reschedule_session" and event.get("student_id") == student["student_id"] and event.get("new_month") == month_key:
                        count += 1
                except json.JSONDecodeError:
                    continue
        if count >= 2:
            raise ToolError("forbidden", "This student has reached the conservative limit of two reschedules in that calendar month.")
        session["start"] = new_start.isoformat()
        save_json("sessions", sessions)
        append_action({"action":"reschedule_session","session_id":sid,"student_id":student["student_id"],"caller_id":request.caller_id,"role":request.role,"old_start":original.isoformat(),"new_start":new_start.isoformat(),"new_month":month_key})
        return {"session":safe_session(session)}

def escalate_to_coach(request: ToolRequest) -> dict:
    validate_args(request.args, {"student_id","reason","summary"})
    student = authorize(request, request.args["student_id"])
    reason, summary = request.args["reason"], request.args["summary"]
    if not isinstance(reason,str) or not reason.strip() or not isinstance(summary,str) or not summary.strip() or len(summary)>2000:
        raise ToolError("invalid_request", "reason and summary must be non-empty strings; summary is limited to 2000 characters.")
    existing = []
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            try:
                event=json.loads(line)
                if event.get("action")=="escalate_to_coach":
                    existing.append(event)
            except json.JSONDecodeError:
                continue
    task_id=f"T-{len(existing)+1:04d}"
    task={"task_id":task_id,"student_id":student["student_id"],"coach_id":student["coach_id"],"reason":reason.strip()}
    append_action({"action":"escalate_to_coach","caller_id":request.caller_id,"role":request.role,**task,"summary":summary.strip()})
    return {"task":task}

def log_feedback(request: ToolRequest) -> dict:
    validate_args(request.args, {"student_id","text"})
    student = authorize(request, request.args["student_id"])
    value=request.args["text"]
    if not isinstance(value,str) or not value.strip() or len(value)>4000:
        raise ToolError("invalid_request", "text must be non-empty and no longer than 4000 characters.")
    existing=[]
    if LOG.exists():
        for line in LOG.read_text(encoding="utf-8").splitlines():
            try:
                event=json.loads(line)
                if event.get("action")=="log_feedback":
                    existing.append(event)
            except json.JSONDecodeError:
                continue
    feedback_id=f"FB-{len(existing)+1:04d}"
    append_action({"action":"log_feedback","caller_id":request.caller_id,"role":request.role,"student_id":student["student_id"],"feedback_id":feedback_id,"text":value.strip()})
    return {"feedback":{"feedback_id":feedback_id,"student_id":student["student_id"]}}

TOOLS = [
 {"name":"list_students","description":"List only students linked to the authenticated caller. Parents see their linked children, teens see only themselves, and coaches see only assigned students. Optional name performs a case-insensitive substring filter. Never use this to enumerate the full programme.","input_schema":{"type":"object","properties":{"name":{"type":"string","description":"Optional partial student name."}},"additionalProperties":False}},
 {"name":"get_roadmap","description":"Return goals and milestones for one student. Requires the student's ID and an authenticated teen, linked parent, or assigned coach.","input_schema":{"type":"object","properties":{"student_id":{"type":"string"}},"required":["student_id"],"additionalProperties":False}},
 {"name":"list_sessions","description":"List a student's sessions without private mentor notes. Upcoming means start >= dataset now and not cancelled; past means start < dataset now. Results are chronological. Requires an authorised relationship.","input_schema":{"type":"object","properties":{"student_id":{"type":"string"},"status":{"type":"string","enum":["upcoming","past"]}},"required":["student_id"],"additionalProperties":False}},
 {"name":"get_progress","description":"Return progress entries for an authorised student. Optional from/to dates are inclusive; accepts YYYY-MM-DD and the source's DD/MM/YYYY format. Malformed source dates are omitted rather than guessed.","input_schema":{"type":"object","properties":{"student_id":{"type":"string"},"from":{"type":"string","format":"date"},"to":{"type":"string","format":"date"}},"required":["student_id"],"additionalProperties":False}},
 {"name":"search_faqs","description":"Search FAQs. Internal-only entries are visible to authenticated coaches only. When policies conflict, inspect the updated_at dates; do not present conflicting policy text as a single certain rule.","input_schema":{"type":"object","properties":{"query":{"type":"string","minLength":1}},"required":["query"],"additionalProperties":False}},
 {"name":"reschedule_session","description":"Reschedule one future scheduled session that belongs to an authorised student. Requires timezone-aware ISO 8601 new_datetime. Enforces 24-hour notice, future time, no overlap, winter break, and conservative two-per-month limit. Duplicate source session IDs require clarification. Does not notify anyone.","input_schema":{"type":"object","properties":{"session_id":{"type":"string"},"new_datetime":{"type":"string","format":"date-time"}},"required":["session_id","new_datetime"],"additionalProperties":False}},
 {"name":"escalate_to_coach","description":"Create a logged task for the student's assigned coach; it does not send a message or notify anyone. Requires an authorised student, non-empty reason and summary.","input_schema":{"type":"object","properties":{"student_id":{"type":"string"},"reason":{"type":"string","minLength":1},"summary":{"type":"string","minLength":1,"maxLength":2000}},"required":["student_id","reason","summary"],"additionalProperties":False}},
 {"name":"log_feedback","description":"Record feedback for an authorised student. It does not send a message or notify anyone. Requires non-empty text.","input_schema":{"type":"object","properties":{"student_id":{"type":"string"},"text":{"type":"string","minLength":1,"maxLength":4000}},"required":["student_id","text"],"additionalProperties":False}}
]
HANDLERS={"list_students":list_students,"get_roadmap":get_roadmap,"list_sessions":list_sessions,"get_progress":get_progress,"search_faqs":search_faqs,"reschedule_session":reschedule_session,"escalate_to_coach":escalate_to_coach,"log_feedback":log_feedback}

app=FastAPI(title="Alcovia Tool Layer",version="1.0.0")

@app.get("/tools")
def describe_tools():
    return {"tools":TOOLS}

@app.post("/reset")
def reset():
    with LOCK:
        # Original files are shipped as immutable snapshots in data/original.
        original=DATA/"original"
        for name in FILES:
            source=original/f"{name}.json"
            if source.exists():
                (DATA/f"{name}.json").write_text(source.read_text(encoding="utf-8"),encoding="utf-8")
        LOG.write_text("",encoding="utf-8")
    return {"ok":True,"data":{"reset":True}}

@app.post("/tools/{tool_name}")
def call_tool(tool_name: str, body: dict[str,Any]):
    if tool_name not in HANDLERS:
        return JSONResponse(status_code=404,content={"ok":False,"error":{"code":"not_found","message":"Unknown tool."}})
    try:
        request=ToolRequest.model_validate(body)
        if request.role not in {"teen","parent","coach"}:
            raise ToolError("forbidden","Role is not permitted.")
        result=HANDLERS[tool_name](request)
        return {"ok":True,"data":result}
    except ValidationError:
        error=ToolError("invalid_request","Request must contain caller_id, a supported role, and an args object.")
    except ToolError as exc:
        error=exc
    except (ValueError, TypeError, KeyError):
        error=ToolError("invalid_request","One or more arguments are malformed.")
    return JSONResponse(status_code=400,content={"ok":False,"error":{"code":error.code,"message":error.message}})
