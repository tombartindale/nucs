// Measure the words in slide diagrams (bcn render): how wide each run of text in an SVG's
// <text>/<tspan>/<textPath> comes out, in document order, with the pinned Chrome. bcn
// compares a translated diagram's widths with the English to flag a label that may no
// longer fit its box. The same order as bcn/diagram.py's runs(): each non-blank text node.
//
// usage: node diagram.mjs <a.svg> [<b.svg> ...]
// stdout: one JSON array of widths (px, as the SVG is laid out at its own size) per file, in order.
import { readFileSync } from 'node:fs'
import puppeteer from 'puppeteer-core'

const files = process.argv.slice(2)

const browser = await puppeteer.launch({
  executablePath: process.env.CHROME_PATH,
  headless: true,
  // --no-sandbox: this runs as root in the Docker image (see card.mjs).
  args: ['--disable-gpu', '--font-render-hinting=none', '--no-sandbox', '--disable-setuid-sandbox'],
})
try {
  for (const file of files) {
    const page = await browser.newPage()
    try {
      // Inline, not as an <img>, so its text can be measured; its own <style> (the theme's
      // fonts, for a translated diagram) applies the same either way.
      const svg = readFileSync(file, 'utf8').replace(/^\s*<\?xml[^>]*\?>/, '')
      await page.setContent(`<!doctype html><html><body style="margin:0">${svg}</body></html>`, { waitUntil: 'load', timeout: 60000 })
      const widths = await page.evaluate(async () => {
        await document.fonts.ready
        const root = document.querySelector('svg')
        const out = []
        if (!root) return out
        const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
        for (let n = walk.nextNode(); n; n = walk.nextNode()) {
          const parent = n.parentElement
          if (!parent || !['text', 'tspan', 'textPath'].includes(parent.localName) || !n.data.trim()) continue
          const range = document.createRange()
          range.selectNodeContents(n)
          out.push(Math.round(range.getBoundingClientRect().width * 10) / 10)
        }
        return out
      })
      process.stdout.write(JSON.stringify(widths) + '\n')
    } finally {
      await page.close()
    }
  }
} finally {
  await browser.close()
}
