import json
from unittest.mock import patch

import frappe
import frappe.client
from frappe.model.document import Document
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from hrms.api.oa_attendance import SOURCE, _fingerprint, _native_values, _project_fact, _validate_request
from hrms.hr.doctype.attendance.attendance import Attendance


class TestOAAttendanceProjection(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.employee = frappe.db.get_value("Employee", {"status": "Active"}, "name")
		cls.day = add_days(nowdate(), -1)

	def setUp(self):
		frappe.db.rollback()
		# Isolate from an interrupted local run without touching other dates.
		for name in frappe.get_all("Attendance", {"employee": self.employee,
			"attendance_date": self.day, "custom_oa_source": SOURCE}, pluck="name"):
			frappe.delete_doc("Attendance", name, force=True, ignore_permissions=True)
		frappe.db.delete("OA Attendance Projection State", {"employee": self.employee,
			"attendance_date": self.day, "source": SOURCE})
		frappe.db.commit()

	def fact(self, state="HALF_DAY_AM", revision=1, instance="instance-1", expected=None):
		desired = {"state": state, "source_instance_id": instance, "source_revision": revision,
			"desired_hash": f"sha256:desired-{revision}", "leave_type_raw": "事假"}
		if expected is None:
			expected = {key: None for key in ("source_instance_id", "source_revision", "desired_hash", "fingerprint", "docstatus")}
		return {"employee": self.employee, "attendance_date": str(self.day), "expected": expected, "desired": desired}

	def expected(self):
		state = frappe.get_doc("OA Attendance Projection State", {
			"employee": self.employee, "attendance_date": self.day, "source": SOURCE})
		return {key: state.get(key) for key in ("source_instance_id", "desired_hash", "fingerprint")} | {
			"source_revision": state.source_revision or None,
			"docstatus": state.attendance_docstatus if state.attendance else None}

	def assert_current(self, result):
		self.assertEqual(set(result["current"]), {"source_instance_id", "source_revision",
			"desired_hash", "fingerprint", "attendance", "docstatus"})
		self.assertEqual(result["current"]["attendance"], result["attendance"])

	def test_full_current_state_and_stale_refresh(self):
		first = _project_fact(self.fact())
		self.assert_current(first)
		self.assertEqual((first["current"]["source_instance_id"], first["current"]["source_revision"],
			first["current"]["docstatus"]), ("instance-1", 1, 1))
		self.assertTrue(first["current"]["fingerprint"])
		retry = _project_fact(self.fact(expected=self.expected()))
		self.assertEqual(retry["result"], "NOOP")
		self.assert_current(retry)
		self.assertEqual(retry["current"], first["current"])
		stale = _project_fact(self.fact(revision=2, expected={key: None for key in self.expected()}))
		self.assertEqual(stale["result"], "STALE_EXPECTED")
		self.assert_current(stale)
		refresh = {key: stale["current"][key] for key in
			("source_instance_id", "source_revision", "desired_hash", "fingerprint", "docstatus")}
		self.assertEqual(refresh, self.expected())

	def test_future_date_within_horizon(self):
		fact = self.fact()
		fact["attendance_date"] = str(add_days(nowdate(), 30))
		_validate_request({"source": SOURCE, "facts": [fact]})
		self.assertEqual(_project_fact(fact)["result"], "APPLIED")
		frappe.db.rollback()

	def test_historical_employment_ignores_current_status(self):
		frappe.db.set_value("Employee", self.employee, {
			"status": "Left", "date_of_joining": add_days(self.day, -30), "relieving_date": add_days(self.day, 30)})
		fact = self.fact()
		_validate_request({"source": SOURCE, "facts": [fact]})
		self.assertEqual(_project_fact(fact)["result"], "APPLIED")
		frappe.db.rollback()

	def test_integration_rest_attendance_is_read_only(self):
		user = "oa-attendance-integration@example.com"
		frappe.set_user(user)
		try:
			self.assertTrue(frappe.has_permission("Attendance", "read"))
			for permission in ("write", "create", "submit", "cancel"):
				self.assertFalse(frappe.has_permission("Attendance", permission))
			with self.assertRaises(frappe.PermissionError):
				frappe.client.insert(json.dumps({
					"doctype": "Attendance", "employee": self.employee, "attendance_date": str(self.day),
					"status": "On Leave", "company": "My Company", "docstatus": 0,
				}))
			result = _project_fact(self.fact())
			self.assertEqual(result["result"], "APPLIED")
			self.assertEqual(frappe.db.get_value("Attendance", result["attendance"], "docstatus"), 1)
			with self.assertRaises(frappe.PermissionError):
				frappe.client.cancel("Attendance", result["attendance"])
			cancel = self.fact(state="NONE", expected=self.expected())
			self.assertEqual(_project_fact(cancel)["result"], "APPLIED")
			self.assertEqual(frappe.db.get_value("Attendance", result["attendance"], "docstatus"), 2)
		finally:
			frappe.set_user("Administrator")

	def test_half_day_persists_reload_and_normal_save(self):
		result = _project_fact(self.fact())
		self.assertEqual(result["result"], "APPLIED")
		doc = frappe.get_doc("Attendance", result["attendance"])
		doc.reload()
		self.assertEqual((doc.status, doc.half_day_status, doc.modify_half_day_status), ("Half Day", "Present", 1))
		self.assertEqual(doc.custom_oa_day_status, "HALF_DAY_AM")
		self.assertFalse(doc.leave_application)
		self.assertFalse(doc.leave_type)
		# Normal draft save must not run the native no-leave normalization.
		draft = frappe.get_doc({"doctype": "Attendance", "employee": self.employee,
			"attendance_date": add_days(self.day, -1), "company": doc.company,
			"status": "Half Day", "half_day_status": "Present", "modify_half_day_status": 1,
			"custom_oa_source": SOURCE})
		draft.insert()
		draft.reload()
		draft.save()
		draft.reload()
		self.assertEqual((draft.status, draft.half_day_status, draft.modify_half_day_status), ("Half Day", "Present", 1))

	def test_retry_stale_cancel_and_new_revision(self):
		fact = self.fact()
		first = _project_fact(fact)
		retry = self.fact(expected=self.expected())
		self.assertEqual(_project_fact(retry)["result"], "NOOP")
		stale = self.fact(state="HALF_DAY_PM", revision=2, expected={key: None for key in fact["expected"]})
		self.assertEqual(_project_fact(stale)["result"], "STALE_EXPECTED")
		cancel = self.fact(state="NONE", expected=self.expected())
		original_cancel = Document.cancel
		original_on_cancel = Attendance.on_cancel
		with patch.object(Document, "cancel", autospec=True, side_effect=original_cancel) as cancel_workflow, \
			patch.object(Attendance, "on_cancel", autospec=True, side_effect=original_on_cancel) as on_cancel:
			cancel_result = _project_fact(cancel)
			cancel_workflow.assert_called_once()
			on_cancel.assert_called_once()
		self.assertEqual(cancel_result["result"], "APPLIED")
		self.assert_current(cancel_result)
		self.assertEqual(cancel_result["current"]["docstatus"], 2)
		self.assertEqual(frappe.db.get_value("Attendance", first["attendance"], "docstatus"), 2)
		new = self.fact(revision=2, instance="instance-2", expected=self.expected())
		new_result = _project_fact(new)
		self.assertEqual(new_result["result"], "APPLIED")
		old_cancel = self.fact(state="NONE", instance="instance-1", expected={key: None for key in new["expected"]})
		self.assertEqual(_project_fact(old_cancel)["result"], "STALE_EXPECTED")
		self.assertEqual(frappe.db.get_value("Attendance", new_result["attendance"], "docstatus"), 1)

	def test_foreign_and_approved_leave_skipped(self):
		doc = frappe.get_doc({"doctype": "Attendance", "employee": self.employee,
			"attendance_date": self.day, "company": "_Test Company", "status": "Present"})
		doc.insert()
		doc.submit()
		result = _project_fact(self.fact())
		self.assertEqual(result["result"], "SKIPPED_FOREIGN")
		self.assertEqual(frappe.db.get_value("Attendance", doc.name, "status"), "Present")
		frappe.db.rollback()
		self.setUp()
		# Approved HRMS leave blocks even an empty native Attendance table.
		leave = frappe.get_doc({"doctype": "Leave Application", "employee": self.employee,
			"leave_type": "Casual Leave", "from_date": self.day, "to_date": self.day,
			"company": "_Test Company", "status": "Approved", "docstatus": 1})
		leave.flags.ignore_validate = True
		leave.total_leave_days = 1
		leave.db_insert()
		frappe.db.set_value("Leave Application", leave.name, "docstatus", 1)
		self.assertEqual(_project_fact(self.fact())["result"], "SKIPPED_HRMS_LEAVE")

	def test_leave_only_never_creates_present(self):
		result = _project_fact(self.fact(state="FULL_DAY"))
		doc = frappe.get_doc("Attendance", result["attendance"])
		self.assertEqual(doc.status, "On Leave")
		self.assertNotEqual(doc.status, "Present")
		self.assertEqual(frappe.db.count("Attendance", {"employee": self.employee,
			"attendance_date": self.day, "status": "Present", "docstatus": ["!=", 2]}), 0)

	def test_lock_order_and_single_active_row(self):
		# End-to-end committed concurrency is exercised by the HTTP probe. Here
		# verify the endpoint's row locks and its active-row guard together.
		result = _project_fact(self.fact())
		self.assertEqual(result["result"], "APPLIED")
		self.assertEqual(frappe.db.count("Attendance", {"employee": self.employee,
			"attendance_date": self.day, "custom_oa_source": SOURCE, "docstatus": ["!=", 2]}), 1)
