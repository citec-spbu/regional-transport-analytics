export function nodeColor(value: number, min: number, max: number): string {
  const ratio = max > min ? (value - min) / (max - min) : 1;
  return `hsl(${Math.round(220 * (1 - ratio))}, 80%, 45%)`;
}

// Общий набор значений и диапазон для отрисовки точек и легенды.
export function nodeMetricScale(values: ReadonlyMap<string, number> = new Map()) {
  let min = Infinity;
  let max = -Infinity;
  for (const value of values.values()) {
    min = Math.min(min, value);
    max = Math.max(max, value);
  }
  return { values, min, max };
}

export type NodeMetricScale = ReturnType<typeof nodeMetricScale>;
