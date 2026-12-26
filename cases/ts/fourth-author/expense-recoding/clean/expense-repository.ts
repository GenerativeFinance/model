export interface Scope {
  orgId: string;
  userId: string;
}

export interface ExpenseRow {
  id: string;
  merchant: string;
  amount_minor: number;
  category: string;
  locked: number;
}

export class ExpenseRepository {
  private readonly db: D1Database;
  private readonly scope: Scope;

  constructor(db: D1Database, scope: Scope) {
    this.db = db;
    this.scope = scope;
  }

  async listByCategory(category: string): Promise<ExpenseRow[]> {
    const { results } = await this.db
      .prepare('SELECT id, merchant, amount_minor, category, locked FROM expenses WHERE org_id = ? AND category = ?')
      .bind(this.scope.orgId, category)
      .all<ExpenseRow>();
    return results;
  }

  async recode(ids: string[], category: string): Promise<number> {
    if (ids.length === 0) return 0;
    const marks = ids.map(() => '?').join(', ');
    const outcome = await this.db
      .prepare(`UPDATE expenses SET category = ?, updated_by = ? WHERE id IN (${marks}) AND locked = 0 AND org_id = ?`)
      .bind(category, this.scope.userId, ...ids, this.scope.orgId)
      .run();
    return outcome.meta.changes;
  }
}
