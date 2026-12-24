def overdue(days_by_invoice: dict[str, int], limit: int) -> list[str]:
    """Invoices strictly older than the limit, oldest first, then by name."""
    late = []
    for name, days in days_by_invoice.items():
        if days > limit:
            late.append(name)
    return sorted(late, key=lambda name: (-days_by_invoice[name], name))
