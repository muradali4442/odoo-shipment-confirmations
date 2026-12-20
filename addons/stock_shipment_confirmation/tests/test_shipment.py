from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import Form, TransactionCase
from odoo.tests.common import new_test_user
from odoo.tools import BinaryBytes


class TestShipmentConfirmation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(cls.env, login="shipment_manager", groups="stock.group_stock_manager")
        cls.worker = new_test_user(cls.env, login="shipment_worker", groups="stock.group_stock_user")
        cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.env.company.id)], limit=1)
        cls.location = cls.warehouse.lot_stock_id
        cls.customer = cls.env.ref("stock.stock_location_customers")
        cls.chair, cls.desk = cls.env["product.product"].create([
            {"name": sku, "default_code": sku, "is_storable": True} for sku in ("CHAIR", "DESK")
        ])
        for product in (cls.chair, cls.desk):
            cls.env["stock.quant"]._update_available_quantity(product, cls.location, 30)
        cls.warehouse.out_type_id.create_backorder = "ask"

    def delivery(self, *products):
        p = self.env["stock.picking"].create({
            "picking_type_id": self.warehouse.out_type_id.id, "location_id": self.location.id,
            "location_dest_id": self.customer.id,
            "move_ids": [Command.create({"product_id": product.id, "product_uom_qty": 10,
                                         "location_id": self.location.id, "location_dest_id": self.customer.id})
                         for product in products],
        })
        p.action_confirm()
        p.action_assign()
        self.assertEqual(p.state, "assigned")
        return p

    def wizard(self, p, *rows, ref="SHIP-1"):
        header = "shipment_ref,delivery_ref,sku,ordered_qty,shipped_qty\n"
        data = header + "".join(f"{ref},{p.name},{row}\n" for row in rows)
        return self.env["stock.shipment.import"].with_user(self.manager).create({
            "picking_id": p.id, "upload": BinaryBytes(data.encode()),
        })

    def test_partial_and_replay(self):
        p = self.delivery(self.chair)
        w = self.wizard(p, "CHAIR,10,7")
        self.assertIn("3 remaining", w.preview)
        self.assertEqual(p.move_ids.quantity, 10)
        w.action_apply()
        self.assertEqual(p.state, "done")
        self.assertEqual(p.move_ids.quantity, 7)
        backorder = p.backorder_ids.ensure_one()
        self.assertEqual(backorder.move_ids.product_uom_qty, 3)
        replay = self.wizard(p, "CHAIR,10,7")
        self.assertIn("already been applied", replay.preview)
        self.assertEqual(replay.action_apply()["res_id"], p.id)
        self.assertEqual(p.backorder_ids, backorder)
        quant = self.env["stock.quant"].search([("location_id", "=", self.customer.id), ("product_id", "=", self.chair.id)])
        self.assertEqual(quant.quantity, 7)
        self.assertEqual(self.env["stock.shipment.receipt"].search_count([("picking_id", "=", p.id)]), 1)
        self.wizard(backorder, "CHAIR,3,3", ref="SHIP-2").action_apply()
        self.assertEqual(quant.quantity, 10)
        self.assertFalse(backorder.backorder_ids)

    def test_invalid_second_line_changes_nothing(self):
        p = self.delivery(self.chair, self.desk)
        w = self.wizard(p, "CHAIR,10,7", "BAD-SKU,10,2")
        self.assertIn("BAD-SKU", w.preview)
        self.assertFalse(w.can_apply)
        with self.assertRaisesRegex(UserError, "BAD-SKU"):
            w.action_apply()
        self.assertEqual(p.state, "assigned")
        self.assertEqual(p.move_ids.mapped("quantity"), [10, 10])
        self.assertFalse(p.backorder_ids)
        self.assertFalse(self.env["stock.shipment.receipt"].search([("picking_id", "=", p.id)]))

    def test_zero_line_and_changed_replay(self):
        p = self.delivery(self.chair, self.desk)
        self.wizard(p, "CHAIR,10,10", "DESK,10,0").action_apply()
        self.assertEqual(p.backorder_ids.move_ids.product_id, self.desk)
        self.assertEqual(self.wizard(p, "DESK,10,0", "CHAIR,10,10").action_apply()["res_id"], p.id)
        with self.assertRaises(UserError):
            self.wizard(p, "CHAIR,10,10", "DESK,10,1").action_apply()
        with self.assertRaises(UserError):
            self.wizard(p.backorder_ids, "DESK,10,10").action_apply()

    def test_csv_and_quantity_validation(self):
        p = self.delivery(self.chair, self.desk)
        for rows in [("CHAIR,10,7",), ("CHAIR,10,7", "CHAIR,10,2"), ("CHAIR,10,11", "DESK,10,1"),
                     ("CHAIR,11,7", "DESK,10,1"), ("CHAIR,10,-1",), ("CHAIR,10,2.5",), ("CHAIR,10,0",)]:
            with self.subTest(rows=rows), self.assertRaises(UserError):
                self.wizard(p, *rows).action_apply()
        w = self.wizard(p, "CHAIR,10,7")
        w.upload = BinaryBytes(b"incorrect,header\n")
        with self.assertRaisesRegex(UserError, "header"):
            w.action_apply()

    def test_native_validation_rollback(self):
        p = self.delivery(self.chair)
        with patch.object(type(p), "button_validate", return_value={"type": "ir.actions.act_window"}):
            with self.assertRaises(UserError):
                self.wizard(p, "CHAIR,10,7").action_apply()
        self.assertEqual(p.move_ids.quantity, 10)
        self.assertFalse(self.env["stock.shipment.receipt"].search([("picking_id", "=", p.id)]))
        self.wizard(p, "CHAIR,10,7").action_apply()

    def test_permissions_and_operation_policy(self):
        p = self.delivery(self.chair)
        w = self.wizard(p, "CHAIR,10,7")
        with self.assertRaises(AccessError):
            w.with_user(self.worker).action_apply()
        with self.assertRaises(AccessError):
            self.env["stock.shipment.receipt"].with_user(self.manager).create({
                "reference": "FICTIONAL", "picking_id": p.id, "quantities": {"CHAIR": [10, 7]},
            })
        p.picking_type_id.create_backorder = "never"
        with self.assertRaisesRegex(UserError, "backorders"):
            w.action_apply()
        self.wizard(p, "CHAIR,10,10").action_apply()
        self.assertFalse(p.backorder_ids)

    def test_review_form_rechecks_reservation(self):
        delivery = self.delivery(self.chair)
        form = Form(self.env["stock.shipment.import"].with_user(self.manager).with_context(
            default_picking_id=delivery.id,
        ))
        form.upload = BinaryBytes((
            "shipment_ref,delivery_ref,sku,ordered_qty,shipped_qty\n"
            f"SHIP-1,{delivery.name},CHAIR,10,7\n"
        ).encode())
        self.assertIn("3 remaining", form.preview)
        wizard = form.save()
        delivery.move_ids.quantity = 5
        with self.assertRaisesRegex(UserError, "reserved"):
            wizard.action_apply()
        self.assertEqual(delivery.state, "assigned")
        self.assertFalse(delivery.backorder_ids)
