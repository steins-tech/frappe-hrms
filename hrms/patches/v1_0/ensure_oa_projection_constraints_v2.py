import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields({
		"Attendance": [
			dict(fieldname="custom_oa_source", fieldtype="Data", label="OA Source",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_source_key", fieldtype="Data", label="OA Source Key",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_instance_id", fieldtype="Data", label="OA Instance ID",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_revision", fieldtype="Int", label="OA Revision",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_day_status", fieldtype="Select", label="OA Day Status",
				options="FULL_DAY\nHALF_DAY_AM\nHALF_DAY_PM", insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_leave_type_raw", fieldtype="Data", label="OA Leave Type",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_desired_hash", fieldtype="Data", label="OA Desired Hash",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_fingerprint", fieldtype="Data", label="OA Fingerprint",
				insert_after="leave_application", read_only=1, no_copy=1),
			dict(fieldname="custom_oa_projected_at", fieldtype="Datetime", label="OA Projected At",
				insert_after="leave_application", read_only=1, no_copy=1),
		]
	}, ignore_validate=True)
	frappe.db.set_value("Custom Field", "Attendance-custom_oa_source", "default", None)
	# Active-row uniqueness is enforced under the Employee/Attendance locks in the
	# endpoint. A database UNIQUE(source_key) would make cancelled history block
	# every later revision of the same employee/date.
	if not frappe.db.table_exists("OA Attendance Projection State"):
		return
	index = "unique_oa_projection_employee_date_source"
	if not frappe.db.sql("SHOW INDEX FROM `tabOA Attendance Projection State` WHERE Key_name=%s", index):
		frappe.db.add_unique("OA Attendance Projection State", ["employee", "attendance_date", "source"], index)


SOURCE = "DINGTALK_OA"
