/** 2026-08-27 §九：前台不得出现这些内部对象名。 */
export const FORBIDDEN_INTERNAL_TERMS: readonly string[] = [
  'Skill',
  'Capability',
  'App',
  'capability_id',
  'input_schema',
  'intent_tags',
  'WorkCandidate',
  'Work Object',
];

export function collectDocumentCopyWithLabels(): string {
  return [
    document.body.textContent,
    ...Array.from(
      document.body.querySelectorAll('[aria-label], [title]'),
      (node) => `${node.getAttribute('aria-label') ?? ''} ${node.getAttribute('title') ?? ''}`,
    ),
  ].join(' ');
}
