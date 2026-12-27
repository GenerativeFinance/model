def overdue(days_by_invoice: dict[str, int], limit: int) -> list[str]:
    """Invoices strictly older than the limit, oldest first, then by name."""
    late = [(-days, name) for name, days in days_by_invoice.items() if days > limit]
    return [name for _, name in sorted(late)]
