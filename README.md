# Warehouse shipment confirmations for Odoo 20

[![Odoo Inventory tests](https://github.com/muradali4442/odoo-shipment-confirmations/actions/workflows/test.yml/badge.svg)](https://github.com/muradali4442/odoo-shipment-confirmations/actions/workflows/test.yml)

A warehouse sends a CSV saying it shipped seven of the ten chairs on a delivery. An inventory administrator can upload it on the **delivery order**, review the quantities, and apply it. Odoo validates seven units, creates a backorder for three, and updates the linked sales order's delivered quantity. Sending the same confirmation twice has no additional effect.

The add-on depends only on Community Inventory (`stock`). The example also installs Sales to show the order-to-delivery relationship. No external API or account is required.

## Run locally

Requires Git and Docker Compose. The demo uses the official Odoo 20.0 and PostgreSQL 17 images, two named volumes, and a loopback-only web port. From a new checkout:

```sh
git clone https://github.com/muradali4442/odoo-shipment-confirmations.git
cd odoo-shipment-confirmations
echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)" > .env
docker compose up -d --wait db
docker compose run --rm -T odoo odoo -d warehouse_demo -i sale_management,stock_shipment_confirmation --with-demo --stop-after-init
docker compose run --rm -T odoo odoo shell -d warehouse_demo < addons/stock_shipment_confirmation/examples/setup_demo.py
docker compose up -d odoo
```

Open [local Odoo](http://localhost:8070). On this fresh demonstration database, sign in with `admin` / `admin`. To use another port, set `ODOO_PORT` in `.env`. Run the seed command again to print the same sales order reference.

## Three-minute walkthrough

1. Open **Inventory → Operations → Deliveries**. Search for `WH/OUT/DEMO-CHAIRS` and open the Ready delivery. Click **Import shipment confirmation**.
2. Upload [chairs-invalid.csv](addons/stock_shipment_confirmation/examples/chairs-invalid.csv). The first line is valid, but the preview identifies `UNKNOWN-CHAIR` on the second line. You cannot apply this file. Cancel and check the delivery is still Ready.
3. Upload [chairs-partial.csv](addons/stock_shipment_confirmation/examples/chairs-partial.csv). The preview shows **10 ordered · 7 shipped · 3 remaining**. Click **Apply reviewed confirmation**. Open the source sales order to see seven delivered. Its deliveries now include the completed transfer and a backorder for three.
4. Reopen the **original completed delivery** and upload the same file. The preview recognizes the prior confirmation. Applying it opens the delivery again. The delivered quantity stays at seven and there is still one backorder.

## File contract

```csv
shipment_ref,delivery_ref,sku,ordered_qty,shipped_qty
DEMO-SHIP-007,WH/OUT/DEMO-CHAIRS,DEMO-OFFICE-CHAIR,10,7
```

- One UTF-8 comma-separated file (up to 1 MiB) confirms one Ready outgoing customer delivery. Use one warehouse shipment reference (up to 128 characters) and the exact Odoo delivery reference on every row.
- Include each open product move once, matched by its unique internal reference on the delivery. Include zero-shipped lines. At least one unit must ship. Include the current ordered quantity and ship no more than is ordered and reserved.
- Use ordinary quantity-tracked goods in whole Units. Handle lots, serials, packages, consigned stock, and already-picked lines through the standard Inventory workflow. Operation types that disallow backorders require manual handling of partial shipments.
- To confirm the remaining goods later, send a **new shipment reference** against the **backorder's delivery reference** and remaining demand. An amended file under a previously applied reference is rejected.

## Implementation and tests

The [import wizard](addons/stock_shipment_confirmation/shipment.py) validates the whole file before writing. Apply locks the delivery and checks the live reservation again. It sets move quantities through the ORM and calls Odoo's native delivery validation. Stock movements, backorder creation, and Sales integration follow the installed Odoo modules. An additional native validation step that still needs a decision rolls the import back for manual handling.

A company-scoped receipt records the reference, delivery and normalized quantities in the same transaction. Database constraints make both the company/reference pair and the delivery unique. The [access rules](addons/stock_shipment_confirmation/security/ir.access.csv) limit imports to inventory administrators. Stock updates run with the reviewer's access rights. Only creation of the otherwise read-only receipt uses elevated access.

Run the [Odoo tests](addons/stock_shipment_confirmation/tests/test_shipment.py) on a separate local database:

```sh
docker compose run --rm -T odoo odoo -d warehouse_ci -i stock_shipment_confirmation --test-tags /stock_shipment_confirmation --stop-after-init
docker compose run --rm -T odoo odoo -d warehouse_ci -u stock_shipment_confirmation --test-tags /stock_shipment_confirmation --stop-after-init
```

The CI workflow runs both gates on pushes to main and pull requests. Cases cover partial and full deliveries, a second shipment against a backorder, duplicate and conflicting confirmations, invalid input, changed reservations after preview, user permissions, and rollback during native validation.

To stop the local demo and keep its database and filestore, run `docker compose down`. Restart it with `docker compose up -d`.

## License

[GNU Lesser General Public License v3](LICENSE).
