/**
 * A link to the cloud provider's own browser shell.
 *
 * The setup commands on these pages create a role or service principal in
 * the reader's account. Running them in the provider's shell rather than a
 * local terminal is both the easier and the safer path, and it is worth
 * saying which:
 *
 *   - It is already signed in as the person reading the page, so there is
 *     no CLI to install, no `az login`/`gcloud auth` first, and no chance
 *     of running the command against the wrong account because a local
 *     profile was left pointing somewhere else.
 *   - Nothing durable lands on their machine. A local CLI run leaves
 *     credentials in ~/.azure or ~/.config/gcloud on whatever laptop
 *     happened to be nearest.
 *
 * A plain link rather than window.open: popup blockers routinely stop the
 * latter on mobile, and a button that silently does nothing is worse than
 * no button. The AWS page opens its console with window.open because it
 * also starts polling for the new role at the same moment, and so has to
 * detect the blocked case to explain itself.
 */
export function CloudShellLink({
  href,
  label,
}: {
  href: string;
  /** e.g. "Azure Cloud Shell" — named, so the destination is no surprise. */
  label: string;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-surface px-3 py-1.5 text-[13px] font-medium text-ink transition-colors hover:border-line-strong hover:bg-sunk"
    >
      Open {label}
      <span aria-hidden>↗</span>
    </a>
  );
}
