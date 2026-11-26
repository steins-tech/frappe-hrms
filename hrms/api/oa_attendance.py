"""LEAVE_ONLY OA attendance projection API (approved Pass 2 contract)."""

import hashlib
import json
from datetime import date

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

SOURCE = "DINGTALK_OA"
STATES = {"FULL_DAY", "HALF_DAY_AM", "HALF_DAY_PM"}
MAX_FACTS = 50
MAX_SPAN_DAYS = 31
MAX_BACKFILL_DAYS = 366


def _source_key(employee, attendance_date):
	return f"{employee}:{attendance_date}"


def _expected(attendance):
	if isinstance(attendance, dict) and "source_instance_id" in attendance:
		return {key: attendance.get(key) for key in (
			"source_instance_id", "source_revision", "desired_hash", "fingerprint", "docstatus")}
	return {
		"source_instance_id": attendance.get("custom_oa_instance_id"),
		"source_revision": attendance.get("custom_oa_revision"),
		"desired_hash": attendance.get("custom_oa_desired_hash"),
		"fingerprint": attendance.get("custom_oa_fingerprint"),
		"docstatus": attendance.get("docstatus"),
	}


def _matches(actual, expected):
	return all(actual.get(key) == expected.get(key) for key in _expected({}))


def _fingerprint(values):
	payload = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
	return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def _native_values(fact, desired):
	state = desired["state"]
	return {
		"employee": fact["employee"],
		"attendance_date": fact["attendance_date"],
		"company": _company(fact["employee"]),
		"status": "On Leave" if state == "FULL_DAY" else "Half Day",
		"half_day_status": None if state == "FULL_DAY" else "Present",
		"modify_half_day_status": 0 if state == "FULL_DAY" else 1,
		"leave_type": None,
		"leave_application": None,
	}


def _company(employee):
	company = frappe.db.get_value("Employee", employee, "company", cache=True)
	if not company:
		frappe.throw(_("Employee company is required"), frappe.ValidationError)
	return company


def _validate_request(payload):
	if not isinstance(payload, dict) or payload.get("source") != SOURCE:
		frappe.throw(_("Unsupported projection source"), frappe.PermissionError)
	facts = payload.get("facts")
	if not isinstance(facts, list) or not 1 <= len(facts) <= MAX_FACTS:
		frappe.throw(_("Projection batch must contain 1 to 50 facts"), frappe.ValidationError)
	today = getdate()
	spans = {}
	keys = set()
	for fact in facts:
		if not isinstance(fact, dict):
			frappe.throw(_("Invalid fact"), frappe.ValidationError)
		employee = fact.get("employee")
		try:
			day = getdate(fact.get("attendance_date"))
		except Exception:
			frappe.throw(_("Invalid attendance date"), frappe.ValidationError)
		if not employee or not frappe.db.exists("Employee", employee):
			frappe.throw(_("Invalid employee"), frappe.ValidationError)
		frappe.has_permission("Employee", "read", doc=employee, throw=True)
		emp = frappe.db.get_value("Employee", employee,
			["date_of_joining", "relieving_date"], as_dict=True)
		if ((emp.date_of_joining and day < getdate(emp.date_of_joining))
			or (emp.relieving_date and day > getdate(emp.relieving_date))):
			frappe.throw(_("Employee is not active on the attendance date"), frappe.ValidationError)
		if abs((today - day).days) > MAX_BACKFILL_DAYS:
			frappe.throw(_("Attendance date is outside the projection window"), frappe.ValidationError)
		key = (employee, day)
		if key in keys:
			frappe.throw(_("Duplicate employee/date in batch"), frappe.ValidationError)
		keys.add(key)
		spans.setdefault(employee, []).append(day)
		if not isinstance(fact.get("expected"), dict) or not isinstance(fact.get("desired"), dict):
			frappe.throw(_("expected and desired are required"), frappe.ValidationError)
		desired = fact["desired"]
		if desired.get("state") not in STATES | {"NONE"}:
			frappe.throw(_("Invalid desired state"), frappe.ValidationError)
		if not desired.get("desired_hash"):
			frappe.throw(_("desired_hash is required"), frappe.ValidationError)
		if desired["state"] != "NONE":
			if not desired.get("source_instance_id") or not isinstance(desired.get("source_revision"), int):
				frappe.throw(_("Source instance and revision are required"), frappe.ValidationError)
			if not isinstance(desired.get("leave_type_raw"), str) or len(desired["leave_type_raw"]) > 255:
				frappe.throw(_("Invalid leave_type_raw"), frappe.ValidationError)
	if any((max(days) - min(days)).days + 1 > MAX_SPAN_DAYS for days in spans.values()):
		frappe.throw(_("Employee date span exceeds 31 days"), frappe.ValidationError)


def _state_for(employee, day):
	rows = frappe.db.sql(
		"""SELECT * FROM `tabOA Attendance Projection State`
		WHERE employee=%s AND attendance_date=%s AND source=%s FOR UPDATE""",
		(employee, day, SOURCE), as_dict=True)
	return rows[0] if rows else None


def _lock_state(employee, day):
	state = _state_for(employee, day)
	if not state:
		state = frappe.get_doc({
			"doctype": "OA Attendance Projection State", "employee": employee,
			"attendance_date": day, "source": SOURCE, "docstatus": 0,
		}).insert(ignore_permissions=True)
	return state


def _lock_attendance(employee, day):
	rows = frappe.db.sql(
		"""SELECT * FROM `tabAttendance`
		WHERE employee=%s AND attendance_date=%s AND docstatus < 2
		ORDER BY name FOR UPDATE""", (employee, day), as_dict=True)
	return rows


def _has_approved_leave(employee, day):
	return bool(frappe.db.exists("Leave Application", {
		"employee": employee, "from_date": ["<=", day], "to_date": [">=", day],
		"status": "Approved", "docstatus": 1,
	}))


def _record_result(state, result, error=None):
	values = {"last_result": result, "last_error": error}
	if isinstance(state, Document):
		state.db_set(values)
	else:
		frappe.db.set_value("OA Attendance Projection State", state.name, values)


def _cas_attendance(name, expected, values, fingerprint, desired_hash, projected_at, cancel=False):
	sets = []
	params = []
	if cancel:
		sets.append("modified=NOW()")
	else:
		for key, value in values.items():
			if key.startswith("_"):
				continue
			sets.append(f"`{key}`=%s")
			params.append(value)
		sets.extend([
			"custom_oa_source=%s", "custom_oa_source_key=%s", "custom_oa_instance_id=%s",
			"custom_oa_revision=%s", "custom_oa_day_status=%s", "custom_oa_leave_type_raw=%s",
			"custom_oa_desired_hash=%s", "custom_oa_fingerprint=%s", "custom_oa_projected_at=%s",
		])
		params.extend([SOURCE, _source_key(values["employee"], values["attendance_date"]),
			values["_instance"], values["_revision"], values["_state"], values["_leave_raw"],
			desired_hash, fingerprint, projected_at])
	predicates = ["name=%s", "custom_oa_source=%s", "custom_oa_source_key=%s",
		"docstatus=%s", "leave_application IS NULL"]
	params.extend([name, SOURCE, _source_key(
		values["employee"], values["attendance_date"]) if values else
		frappe.db.get_value("Attendance", name, "custom_oa_source_key"), expected["docstatus"]])
	for column, key in (("custom_oa_instance_id", "source_instance_id"),
		("custom_oa_revision", "source_revision"), ("custom_oa_desired_hash", "desired_hash"),
		("custom_oa_fingerprint", "fingerprint")):
		if expected.get(key) is None:
			predicates.append(f"{column} IS NULL")
		else:
			predicates.append(f"{column}=%s")
			params.append(expected[key])
	result = frappe.db.sql(
		f"UPDATE `tabAttendance` SET {', '.join(sets)} WHERE {' AND '.join(predicates)}", params)
	return frappe.db._cursor.rowcount == 1


def _response(employee, day, state, current, result, attendance=None):
	return {
		"employee": employee, "attendance_date": str(day), "result": result,
		"attendance": attendance if attendance is not None else state.attendance,
		"current": {
			"source_instance_id": current["source_instance_id"],
			"source_revision": current["source_revision"],
			"desired_hash": current["desired_hash"],
			"fingerprint": current["fingerprint"],
			"attendance": attendance if attendance is not None else state.attendance,
			"docstatus": current["docstatus"],
		},
	}


def _project_fact(fact):
	employee, day = fact["employee"], getdate(fact["attendance_date"])
	# Employee row lock serializes first insert for this employee/date across workers.
	frappe.db.sql("SELECT name FROM `tabEmployee` WHERE name=%s FOR UPDATE", employee)
	state = _lock_state(employee, day)
	expected = fact["expected"]
	current = _expected({"source_instance_id": state.source_instance_id,
		"source_revision": state.source_revision or None, "desired_hash": state.desired_hash,
		"fingerprint": state.fingerprint, "docstatus": state.attendance_docstatus if state.attendance else None})
	if not state.attendance:
		current = {key: None for key in current}
	if not _matches(current, expected):
		_record_result(state, "STALE_EXPECTED")
		return _response(employee, day, state, current, "STALE_EXPECTED")

	rows = _lock_attendance(employee, day)
	desired = fact["desired"]
	# Check all conflicts before deciding no-op or cancel.
	if _has_approved_leave(employee, day) or any(row.leave_application for row in rows):
		_record_result(state, "SKIPPED_HRMS_LEAVE")
		return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_HRMS_LEAVE"}
	oa_rows = [row for row in rows if row.custom_oa_source == SOURCE]
	foreign = [row for row in rows if row.custom_oa_source != SOURCE]
	if foreign:
		_record_result(state, "SKIPPED_FOREIGN")
		return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_FOREIGN"}
	if len(oa_rows) > 1:
		_record_result(state, "SKIPPED_CONFLICT")
		return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_CONFLICT"}
	attendance = oa_rows[0] if oa_rows else None
	if attendance and _matches(_expected(attendance), expected):
		pass
	elif attendance:
		_record_result(state, "SKIPPED_CONFLICT")
		return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_CONFLICT"}
	elif any(expected.get(key) is not None for key in ("source_instance_id", "source_revision", "desired_hash", "fingerprint", "docstatus")):
		cancelled = frappe.get_doc("Attendance", state.attendance) if state.attendance else None
		if not cancelled or cancelled.docstatus != 2 or not _matches(_expected(cancelled), expected):
			_record_result(state, "SKIPPED_CONFLICT")
			return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_CONFLICT"}

	if _matches(current, {"source_instance_id": desired.get("source_instance_id"),
		"source_revision": desired.get("source_revision"), "desired_hash": desired["desired_hash"],
		"fingerprint": state.fingerprint, "docstatus": state.attendance_docstatus}) and (
		(desired["state"] == "NONE" and not attendance)
		or (desired["state"] != "NONE" and attendance)
	):
		_record_result(state, "NOOP")
		return _response(employee, day, state, current, "NOOP")

	projected_at = frappe.utils.now_datetime()
	values = None
	fingerprint = None
	if desired["state"] != "NONE":
		values = _native_values(fact, desired)
		values.update({"_instance": desired["source_instance_id"], "_revision": desired["source_revision"],
			"_state": desired["state"], "_leave_raw": desired["leave_type_raw"]})
		fingerprint = _fingerprint(values)

	if attendance:
		expected_att = _expected(attendance)
		if not _cas_attendance(attendance.name, expected_att, values or {}, fingerprint,
			desired["desired_hash"], projected_at, cancel=desired["state"] == "NONE"):
			_record_result(state, "SKIPPED_CONFLICT")
			return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_CONFLICT"}
		if desired["state"] == "NONE":
			doc = frappe.get_doc("Attendance", attendance.name)
			if doc.docstatus != 1:
				_record_result(state, "SKIPPED_CONFLICT")
				return {"employee": employee, "attendance_date": str(day), "result": "SKIPPED_CONFLICT"}
			doc.flags.ignore_permissions = True
			doc.cancel()
			attendance = doc
	else:
		if desired["state"] == "NONE":
			pass
		else:
			doc_values = {k: v for k, v in values.items() if not k.startswith("_")}
			doc_values.update({
				"custom_oa_source": SOURCE, "custom_oa_source_key": _source_key(employee, day),
				"custom_oa_instance_id": desired["source_instance_id"], "custom_oa_revision": desired["source_revision"],
				"custom_oa_day_status": desired["state"], "custom_oa_leave_type_raw": desired["leave_type_raw"],
				"custom_oa_desired_hash": desired["desired_hash"], "custom_oa_fingerprint": fingerprint,
				"custom_oa_projected_at": projected_at,
			})
			doc = frappe.get_doc({"doctype": "Attendance", **doc_values})
			doc.insert(ignore_permissions=True)
			doc.flags.ignore_permissions = True
			doc.submit()
			attendance = doc

	state_values = {
		"desired_state": desired["state"], "desired_hash": desired["desired_hash"],
		"source_instance_id": desired.get("source_instance_id"), "source_revision": desired.get("source_revision") or 0,
		"fingerprint": (fingerprint if fingerprint is not None else state.fingerprint), "attendance": attendance.name if attendance else None,
		"attendance_docstatus": (2 if desired["state"] == "NONE" else attendance.docstatus) if attendance else 0,
		"last_result": "APPLIED", "last_error": None, "last_applied_at": projected_at,
	}
	if isinstance(state, Document):
		state.db_set(state_values)
	else:
		frappe.db.set_value("OA Attendance Projection State", state.name, state_values)
	current = _expected({
		"source_instance_id": desired.get("source_instance_id"),
		"source_revision": desired.get("source_revision"),
		"desired_hash": desired["desired_hash"],
		"fingerprint": state_values["fingerprint"],
		"docstatus": attendance.docstatus if attendance else None,
	})
	return _response(employee, day, state, current, "APPLIED", attendance=attendance.name if attendance else None)


@frappe.whitelist(methods=["POST"])
def project():
	"""Apply a batch of OA leave facts. Each day is isolated with a savepoint."""
	frappe.has_permission("OA Attendance Projection State", "write", throw=True)
	payload = frappe.request.get_json(silent=True) or frappe.form_dict
	_validate_request(payload)
	results = []
	for fact in payload["facts"]:
		savepoint = f"oa_projection_{len(results)}"
		frappe.db.savepoint(savepoint)
		try:
			frappe.db.sql("SELECT GET_LOCK(%s, 30)", ("oa_projection_" + fact["employee"],))
			results.append(_project_fact(fact))
		except (frappe.ValidationError, frappe.PermissionError, frappe.DuplicateEntryError) as exc:
			frappe.db.rollback(save_point=savepoint)
			results.append({"employee": fact.get("employee"), "attendance_date": fact.get("attendance_date"),
				"result": "REJECTED", "error": str(exc).split("\n")[0][:500]})
		except Exception:
			frappe.db.rollback(save_point=savepoint)
			frappe.log_error(title="OA attendance projection failed")
			results.append({"employee": fact.get("employee"), "attendance_date": fact.get("attendance_date"),
				"result": "REJECTED", "error": "Projection failed"})
		finally:
			frappe.db.sql("SELECT RELEASE_LOCK(%s)", ("oa_projection_" + fact["employee"],))
	return {"source": SOURCE, "results": results}
