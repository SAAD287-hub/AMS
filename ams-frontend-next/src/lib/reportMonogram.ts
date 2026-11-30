const MONOGRAM_STOPWORDS = new Set(["and", "of", "to", "the", "a"]);

/** Two-letter tag for the collapsed report-catalog rail, e.g. "Low Stock and Stock Risk" -> "LS". */
export function reportMonogram(title: string): string {
  const words = title
    .split(/[\s\-/]+/)
    .filter(word => word && !MONOGRAM_STOPWORDS.has(word.toLowerCase()));
  return words.slice(0, 2).map(word => word[0]!.toUpperCase()).join("");
}
