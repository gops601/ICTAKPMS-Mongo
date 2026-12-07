import StatusBadge from './StatusBadge'

/** Tag showing whether a batch / project is a regular Project or an Internship. Batches saved before the field read as projects. */
export default function KindBadge({ kind }) {
  return kind === 'internship' ? <StatusBadge tone="orange">Internship</StatusBadge> : <StatusBadge tone="grey">Project</StatusBadge>
}
