import { AmountTextError, parseAmount } from './amount-text.ts';

export interface ImportedBill {
  vendor: string;
  billNumber: string;
  amountMinor: number;
}

export interface ImportReport {
  bills: ImportedBill[];
  problems: { line: number; message: string }[];
  totalMinor: number;
}

export function importBills(csv: string): ImportReport {
  const report: ImportReport = { bills: [], problems: [], totalMinor: 0 };
  const seen = new Set<string>();
  const lines = csv.split(/\r?\n/).slice(1);

  lines.forEach((line, index) => {
    if (line.trim() === '') return;
    const lineNumber = index + 2;
    const [vendor = '', billNumber = '', amount = ''] = line.split(';').map((field) => field.trim());
    const identity = `${vendor}|${billNumber}`;
    if (!vendor || !billNumber) {
      report.problems.push({ line: lineNumber, message: 'Vendor and bill number are required' });
      return;
    }
    if (seen.has(identity)) {
      report.problems.push({ line: lineNumber, message: `Bill ${billNumber} is listed twice` });
      return;
    }
    try {
      const amountMinor = parseAmount(amount);
      seen.add(identity);
      report.bills.push({ vendor, billNumber, amountMinor });
      report.totalMinor += amountMinor;
    } catch (error) {
      if (!(error instanceof AmountTextError)) throw error;
      report.problems.push({ line: lineNumber, message: error.message });
    }
  });
  return report;
}
