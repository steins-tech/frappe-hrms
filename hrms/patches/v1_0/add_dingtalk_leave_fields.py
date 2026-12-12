import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	"""钉钉请假的幂等键：审批实例号 + 段号。

	两个字段都在 Leave Application 上，都允许提交后修改——一张钉钉审批可能被拆成头尾两段，
	各自成单后还要回写段号；不允许提交后修改的话第二次写就是 417。

	`search_index` 只给实例号：异步重试和撤销都按实例号回查，段号只在实例号命中之后才用。
	"""
	create_custom_fields(
		{
			"Leave Application": [
				dict(
					fieldname="custom_dingtalk_instance_id",
					fieldtype="Data",
					label="DingTalk Instance",
					insert_after="employee",
					read_only=1,
					no_copy=1,
					allow_on_submit=1,
					search_index=1,
				),
				dict(
					fieldname="custom_dingtalk_segment",
					fieldtype="Int",
					label="DingTalk Segment",
					insert_after="custom_dingtalk_instance_id",
					read_only=1,
					no_copy=1,
					allow_on_submit=1,
				),
			]
		},
		ignore_validate=True,
	)