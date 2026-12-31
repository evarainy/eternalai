export function runningBrowserRun() {
  return {
    schema_version: 'browser.run.v1',
    task_id: 'task_1',
    run_id: 'run_1',
    state_revision: 2,
    status: 'running',
    progress: { phase: 'running', completed_steps: 1, total_steps: 3 },
    cancel: { requested: false, acknowledged: false },
    result: null,
    artifacts: [],
    draft: null,
  };
}
