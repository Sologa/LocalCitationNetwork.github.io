const { chromium } = require('playwright')
const fs = require('node:fs')

const url = 'http://127.0.0.1:8765/evidence/0506-current-citation-network/viewer/'
let browser

async function main () {
  browser = await chromium.launch({
    headless: true,
    executablePath: '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
  })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const consoleErrors = []
  page.on('console', message => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })
  await page.goto(url, { waitUntil: 'networkidle' })
  await page.locator('#status.ok').waitFor({ timeout: 120000 })

  const stats = await page.evaluate(() => ({
    nodes: document.querySelector('#total-nodes')?.textContent?.trim(),
    edges: document.querySelector('#total-edges')?.textContent?.trim(),
    isolates: document.querySelector('#total-isolates')?.textContent?.trim()
  }))
  if (stats.nodes !== '911' || stats.edges !== '1641' || stats.isolates !== '284') {
    throw new Error('real graph stats mismatch: ' + JSON.stringify(stats))
  }

  await page.setViewportSize({ width: 390, height: 844 })
  await page.waitForTimeout(500)
  const narrow = await page.evaluate(() => {
    const selectors = ['.hero', '.toolbar', '.stats', '.workspace', '#status']
    const boxes = selectors.map(selector => {
      const rect = document.querySelector(selector).getBoundingClientRect()
      return { selector, left: rect.left, right: rect.right, width: rect.width }
    })
    return {
      innerWidth: window.innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      boxes
    }
  })
  if (narrow.scrollWidth > narrow.innerWidth + 1) {
    throw new Error('narrow viewport has horizontal document overflow: ' + JSON.stringify(narrow))
  }
  if (narrow.boxes.some(box => box.left < -1 || box.right > narrow.innerWidth + 1)) {
    throw new Error('narrow viewport panel escapes boundary: ' + JSON.stringify(narrow))
  }
  await page.screenshot({ path: '/private/tmp/graphqa-narrow.png', fullPage: false })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.locator('#reset-button').evaluate(button => button.click())
  const backgroundFilter = page.locator('#label-filters label').filter({ hasText: 'background' }).locator('input')
  const ordinaryFilter = page.locator('#lane-filters label').filter({ hasText: 'ordinary' }).locator('input')
  await backgroundFilter.check()
  await ordinaryFilter.check()
  await page.waitForFunction(() =>
    document.querySelector('#visible-nodes')?.textContent?.trim() === '56' &&
    document.querySelector('#visible-edges')?.textContent?.trim() === '19'
  )
  const filteredCanvas = page.locator('#network canvas').first()
  await filteredCanvas.evaluate(element => element.scrollIntoView({ block: 'center' }))
  const filteredBox = await filteredCanvas.boundingBox()
  if (!filteredBox) throw new Error('filtered network canvas is unavailable')
  await page.mouse.move(filteredBox.x + filteredBox.width / 2, filteredBox.y + filteredBox.height / 2)
  const zoomIn = page.locator('.vis-zoomIn')
  if (await zoomIn.count()) {
    for (let index = 0; index < 5; index += 1) {
      await zoomIn.evaluate(button => button.click())
    }
  } else {
    await page.mouse.wheel(0, -2400)
  }
  await page.waitForTimeout(300)
  await page.screenshot({ path: '/private/tmp/graphqa-arrows.png', fullPage: false })
  await backgroundFilter.uncheck()
  await ordinaryFilter.uncheck()
  await page.evaluate(() => window.scrollTo(0, 0))
  await page.locator('#search').fill('WK000113')
  await page.waitForFunction(() => document.querySelector('#visible-nodes')?.textContent?.trim() === '1')
  const canvas = page.locator('#network canvas').first()
  await canvas.evaluate(element => element.scrollIntoView({ block: 'center' }))
  await page.waitForTimeout(300)
  const box = await canvas.boundingBox()
  if (!box) throw new Error('network canvas is unavailable')
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
  await page.waitForTimeout(300)
  const detail = await page.evaluate(() => ({
    hidden: document.querySelector('#detail-list').hidden,
    text: document.querySelector('#detail-list').textContent,
    doiHidden: document.querySelector('#doi-link').hidden
  }))
  if (detail.hidden || !detail.text.includes('WK000113') || detail.doiHidden) {
    throw new Error('canvas click did not expose the selected node detail: ' + JSON.stringify(detail))
  }
  const tooltip = await page.evaluate(() => {
    const element = document.querySelector('.vis-tooltip')
    if (!element || getComputedStyle(element).visibility === 'hidden') return null
    const rect = element.getBoundingClientRect()
    return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, viewportWidth: innerWidth }
  })
  if (tooltip && (tooltip.left < -1 || tooltip.right > tooltip.viewportWidth + 1)) {
    throw new Error('node tooltip escapes the viewport: ' + JSON.stringify(tooltip))
  }
  await page.mouse.move(10, 10)
  await page.waitForTimeout(300)
  await page.locator('.workspace').evaluate(element => element.scrollIntoView({ block: 'start' }))
  await page.screenshot({ path: '/private/tmp/graphqa-node-detail.png', fullPage: false })

  const html = fs.readFileSync(
    'evidence/0506-current-citation-network/viewer/index.html',
    'utf8'
  )
  if (!html.includes("arrows: 'to'") || !html.includes('to: { enabled: true')) {
    throw new Error('directed arrowhead rendering is not enabled in the delivered viewer')
  }
  if (consoleErrors.length) {
    throw new Error('console errors: ' + JSON.stringify(consoleErrors))
  }
  console.log(JSON.stringify({
    status: 'PASS',
    stats,
    narrow,
    node_detail: detail,
    tooltip,
    directed_arrowheads_enabled: true,
    console_errors: consoleErrors,
    screenshots: [
      '/private/tmp/graphqa-narrow.png',
      '/private/tmp/graphqa-arrows.png',
      '/private/tmp/graphqa-node-detail.png'
    ]
  }))
  await browser.close()
  browser = null
}

main().catch(async error => {
  console.error(error.stack || String(error))
  if (browser) await browser.close()
  process.exitCode = 1
})
