/** The offline scorecard and the qualification history are separate inputs. Only the latter can complete a phase. */
import { evaluate, GATES, type Evidence, type Gate } from './gates.ts';
import type { PhaseReport } from './phases.ts';

export function offlineReadiness(phases: PhaseReport, evidence: Partial<Record<Gate, readonly Evidence[]>>, source: { revision: string; tree: string } | null = null) {
  return {
    contract: 'cf.evaluation.readiness.v1',
    integration: 'mock',
    criteria: phases.criteria,
    source,
    authorizes: false,
    ci: 'not_assessed',
    phases: phases.phases.map((phase, index) => {
      const { gate } = phase;
      const measured = evidence[gate] ?? [];
      if (measured.some((row) => row.integration !== 'mock')) throw new RangeError('live evidence belongs to qualification history');
      const verdict = evaluate(gate, measured);
      return {
        phase: index + 1,
        gate,
        predecessor: phases.phases[index - 1]?.gate ?? null,
        review: phase.review,
        complete: phase.complete,
        blockers: [...phases.problems, ...phase.problems, ...(index > 0 && !phases.phases[index - 1]?.complete ? ['earlier_phase_open'] : [])],
        requirements: GATES[gate].map((requirement) => ({
          id: requirement.id,
          minimum_cases: requirement.cases,
          minimum_share: requirement.minimum,
          critical_misses_required: requirement.critical ?? false,
          offline_status: verdict.requirements[requirement.id],
          offline_measurements: measured.filter((row) => row.requirement === requirement.id).map((row) => ({
            integration: row.integration, cases: row.cases, good: row.good, critical_misses: row.criticalMisses ?? null, source: row.source,
          })),
          qualification_status: phase.observed[requirement.id] ?? 'not_run',
        })),
      };
    }),
  } as const;
}
