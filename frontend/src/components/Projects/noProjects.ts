/**
 * What an empty project list says. Someone who was invited but whose email
 * address is not verified sees no projects (increment 22), so say why.
 */
export function noProjectsDescription(emailUnverified: boolean): string {
  return emailUnverified
    ? "Were you invited to a project? Your email address is not verified yet, so the invitation can't be linked to you. Open the verification email we sent you, then sign out and sign in again."
    : "Create your first project to start logging inspections."
}
