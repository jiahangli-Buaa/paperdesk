const explicitCodes = new Set(['unsupported_journal','unrecognized_table','sso_login_required',
  'elsevier_login_incomplete','elsevier_action_required','elsevier_credentials_rejected','elsevier_login_unavailable',
  'orcid_login_incomplete','orcid_authorization_required','orcid_login_unavailable']);

export function ssoReaderErrorCode(error, stage) {
  if (explicitCodes.has(error.message)) return error.message;
  if (stage === 'browser') return 'browser_unavailable';
  if (error.name === 'TimeoutError' && /^page\.goto:/.test(error.message)) return 'site_unavailable';
  // A navigation or element timeout does not establish a missing credential.
  return 'read_incomplete';
}
