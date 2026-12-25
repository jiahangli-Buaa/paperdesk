// Keep earlier rounds for date provenance, but never let them end a search.
const key = value => String(value || '').normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase();
export function parts(value) {
  const number = key(value);
  const suffix = /(?:\.r|(?<=\d)r)(\d+)$/.exec(number);
  return suffix ? [number.slice(0,suffix.index), Number(suffix[1])] : [number, 0];
}
export function matchesSeries(paper, row) {
  if (!paper.number) return Boolean(key(paper.title_en)) && key(paper.title_en) === key(row.title_en);
  return parts(paper.number)[0] === parts(row.number)[0];
}
export function coversCurrentRound(paper, row) {
  if (!matchesSeries(paper, row)) return false;
  const round = parts(row.number)[1], known = parts(paper.number)[1];
  return round > known || (round === known && !paper.resubmitted);
}
