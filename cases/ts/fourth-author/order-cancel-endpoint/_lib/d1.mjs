import { DatabaseSync } from 'node:sqlite';

class Statement {
  constructor(db, sql, args = []) {
    this.db = db;
    this.sql = sql;
    this.args = args;
  }
  bind(...args) {
    return new Statement(this.db, this.sql, args);
  }
  async first() {
    const row = this.db.prepare(this.sql).get(...this.args);
    return row ? { ...row } : null;
  }
  async all() {
    return { results: this.db.prepare(this.sql).all(...this.args).map((row) => ({ ...row })) };
  }
  runNow() {
    const out = this.db.prepare(this.sql).run(...this.args);
    return { success: true, meta: { changes: Number(out.changes) } };
  }
  async run() {
    return this.runNow();
  }
}

export function openD1(schema) {
  const db = new DatabaseSync(':memory:');
  db.exec(schema);
  return {
    prepare: (sql) => new Statement(db, sql),
    async batch(statements) {
      db.exec('BEGIN');
      try {
        const out = statements.map((s) => s.runNow());
        db.exec('COMMIT');
        return out;
      } catch (error) {
        db.exec('ROLLBACK');
        throw error;
      }
    },
    row: (sql, ...args) => ({ ...db.prepare(sql).get(...args) }),
    rows: (sql, ...args) => db.prepare(sql).all(...args).map((r) => ({ ...r })),
  };
}

export function openKV(entries = {}) {
  const data = new Map(Object.entries(entries));
  return {
    async get(key, type) {
      const value = data.get(key) ?? null;
      return value !== null && type === 'json' ? JSON.parse(value) : value;
    },
    async put(key, value) {
      data.set(key, value);
    },
    async delete(key) {
      data.delete(key);
    },
  };
}
