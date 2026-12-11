"""Text formatting helpers for the command line interface."""

from __future__ import annotations

from typing import Any, Iterable, Sequence

from .money import format_cents


def table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    """Render a compact, left-aligned plain text table."""

    string_rows = [[("" if cell is None else str(cell)) for cell in row] for row in rows]
    widths = [len(str(header)) for header in headers]
    for row in string_rows:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(str(header).ljust(widths[i]) for i, header in enumerate(headers))]
    lines.append("  ".join("-" * width for width in widths))
    for row in string_rows:
        lines.append(
            "  ".join(
                cell.ljust(widths[i]) if i < len(widths) else cell
                for i, cell in enumerate(row)
            ).rstrip()
        )
    return "\n".join(lines)


def invoice_row(invoice: dict[str, Any]) -> list[object]:
    return [
        invoice.get("invoice_no") or invoice.get("invoice_id") or "",
        invoice.get("customer", ""),
        format_cents(int(invoice.get("amount_cents", invoice.get("total_cents", 0)))),
        format_cents(int(invoice.get("paid_cents", 0))),
        format_cents(int(invoice.get("balance_cents", 0))),
        invoice.get("status", ""),
        invoice.get("issued_at", ""),
    ]


def invoice_table(invoices: list[dict[str, Any]]) -> str:
    return table(
        ["Invoice", "Customer", "Total", "Paid", "Balance", "State", "Issued"],
        [invoice_row(invoice) for invoice in invoices],
    )


def format_invoice(invoice: dict[str, Any]) -> str:
    lines = [
        f"Invoice {invoice.get('invoice_no') or invoice.get('invoice_id')}",
        f"Customer: {invoice.get('customer', '')}",
        f"State:    {invoice.get('status', '')}",
        f"Total:    {format_cents(int(invoice.get('amount_cents', invoice.get('total_cents', 0))))}",
        f"Paid:     {format_cents(int(invoice.get('paid_cents', 0)))}",
        f"Balance:  {format_cents(int(invoice.get('balance_cents', 0)))}",
        f"Issued:   {invoice.get('issued_at', '')}",
    ]
    if invoice.get("notes"):
        lines.append(f"Notes:    {invoice['notes']}")
    payments = invoice.get("payments") or []
    if payments:
        lines.append("")
        lines.append("Payments:")
        for payment in payments:
            lines.append(
                "  {date}  {amount}  {reference}".format(
                    date=payment.get("paid_at", ""),
                    amount=format_cents(int(payment.get("amount_cents", 0))),
                    reference=payment.get("reference") or "",
                ).rstrip()
            )
    lines_data = invoice.get("lines") or []
    if lines_data:
        lines.append("")
        lines.append("Lines:")
        for item in lines_data:
            lines.append(
                "  {description}  x{quantity:g}  {amount}".format(
                    description=item.get("description", ""),
                    quantity=float(item.get("quantity", 1)),
                    amount=format_cents(int(item.get("amount_cents", 0))),
                )
            )
    return "\n".join(lines)


def format_report(report: dict[str, Any]) -> str:
    lines = []
    scope = report.get("customer") or "all customers"
    lines.append(f"Outstanding report for {scope}")
    lines.append(f"Invoices: {report.get('invoice_count', 0)}")
    lines.append(f"Total:    {format_cents(int(report.get('total_cents', 0)))}")
    lines.append(f"Paid:     {format_cents(int(report.get('paid_cents', 0)))}")
    lines.append(f"Balance:  {format_cents(int(report.get('balance_cents', 0)))}")
    invoices = report.get("invoices") or []
    if invoices:
        lines.append("")
        lines.append(invoice_table(invoices))
    return "\n".join(lines)


def format_quote(quote: dict[str, object]) -> str:
    return "\n".join(
        [
            f"Tariff:      {quote['tariff_name']} ({quote['tariff']})",
            f"Base:        {format_cents(int(quote['base_cents']))}",
            f"Weight:      {format_cents(int(quote['weight_cents']))}",
            f"Distance:    {format_cents(int(quote['distance_cents']))}",
            f"Accessorial: {format_cents(int(quote['accessorial_cents']))}",
            f"Fuel:        {format_cents(int(quote['fuel_cents']))}",
            f"Minimum:     {format_cents(int(quote['minimum_adjustment_cents']))}",
            f"Total:       {format_cents(int(quote['total_cents']))}",
        ]
    )
