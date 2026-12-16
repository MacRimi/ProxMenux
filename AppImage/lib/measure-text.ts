// The width in pixels of the widest of `texts` in the page font, with the
// given weight and size, or 0 where there is no browser to measure in. Lists
// use it to give a column the width of its longest name.
let measureCanvas: HTMLCanvasElement | null = null

export function measureText(texts: string[], weight: number, size: number): number {
  if (typeof document === "undefined" || texts.length === 0) return 0
  measureCanvas ??= document.createElement("canvas")
  const context = measureCanvas.getContext("2d")
  if (!context) return 0
  context.font = `${weight} ${size}px ${getComputedStyle(document.body).fontFamily}`
  return Math.max(0, ...texts.map((text) => context.measureText(text).width))
}
