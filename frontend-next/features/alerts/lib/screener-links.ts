/** Keep the account resolved by AlertsScopeGate when leaving the classic library. */
export function screenerLinks(scope: string | null) {
  const account = scope ? `scope=${encodeURIComponent(scope)}` : "";
  const extra = account ? `&${account}` : "";
  return {
    classic: `/alerts/screeners?view=classic${extra}`,
    advanced: `/alerts/screeners/new?mode=advanced${extra}`,
    scopeQuery: account ? `?${account}` : "",
  };
}
