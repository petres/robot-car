// Drives the web app in headless Chrome over CDP and checks what reaches the fake car.
// usage (from web/): pixi run test-ui   (run_ui.sh starts fake car, backend, dev server)
// needs ports 18000, 18888, 9333, 18100, 18180, 18181; CHROME=<binary> overrides google-chrome-stable
import { readFileSync } from 'node:fs'
import { spawn } from 'node:child_process'

const FAKE_LOG = process.argv[2]
const WORK = new URL('.work/', import.meta.url).pathname
const APP = process.env.APP || 'http://localhost:18000'
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const failures = []
const check = (name, ok, detail = '') => {
    console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? `  [${detail}]` : ''}`)
    if (!ok) failures.push(name)
}

const chrome = spawn(process.env.CHROME || 'google-chrome-stable', ['--headless=new', '--remote-debugging-port=9333', `--user-data-dir=${WORK}chrome-profile`,
    '--no-first-run', '--no-default-browser-check', '--window-size=1200,900', 'about:blank'], { stdio: 'ignore' })

let targets
for (let i = 0; i < 50 && !targets; i++) {
    await sleep(200)
    try { targets = await (await fetch('http://127.0.0.1:9333/json/list')).json() } catch {}
}
const page = targets.find((t) => t.type === 'page')
const ws = new WebSocket(page.webSocketDebuggerUrl)
await new Promise((r) => ws.addEventListener('open', r))
let id = 0
const pendingCalls = new Map()
const errors = []
ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data)
    if (msg.id && pendingCalls.has(msg.id)) {
        pendingCalls.get(msg.id)(msg)
        pendingCalls.delete(msg.id)
    } else if (msg.method === 'Runtime.exceptionThrown') {
        errors.push(msg.params.exceptionDetails.exception?.description || msg.params.exceptionDetails.text)
    } else if (msg.method === 'Runtime.consoleAPICalled' && msg.params.type === 'error') {
        errors.push(msg.params.args.map((a) => a.value ?? a.description).join(' '))
    }
})
const cdp = (method, params = {}) => new Promise((resolve) => {
    id += 1
    pendingCalls.set(id, resolve)
    ws.send(JSON.stringify({ id, method, params }))
})
const evaluate = async (expr) => (await cdp('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true })).result?.result?.value

const carLines = () => readFileSync(FAKE_LOG, 'utf8').split('\n').filter((l) => l.includes(' cmd '))
const carCommands = () => carLines().map((l) => l.split(' cmd ')[1])
const parse = (c) => { try { return JSON.parse(c) } catch { return c } }
const since = (n) => carCommands().slice(n).map(parse)
const sinceTimed = (n) => carLines().slice(n).map((l) => ({ t: parseFloat(l), ...parse(l.split(' cmd ')[1]) }))
// directions of the rocker commands, repeated ones (ramp steps) collapsed
const dirs = (cmds) => cmds.filter((c) => c.N === 102).map((c) => c.D1).filter((d, i, a) => i === 0 || d !== a[i - 1])
const noRepeats = (cmds) => cmds.every((c, i) => i === 0 || JSON.stringify(c) !== JSON.stringify(cmds[i - 1]))
const rampOk = (cmds) => cmds.every((c, i) => i === 0 || c.N !== 102 || cmds[i - 1].N !== 102 || c.D1 !== cmds[i - 1].D1
    || c.D2 - cmds[i - 1].D2 <= 20)
const key = async (type, k, code) => cdp('Input.dispatchKeyEvent', { type, key: k, code: k, windowsVirtualKeyCode: code, nativeVirtualKeyCode: code })

await cdp('Runtime.enable')
await cdp('Page.enable')

// --- full page -------------------------------------------------------------
await cdp('Page.navigate', { url: `${APP}/` })
await sleep(3000)
const text = await evaluate('document.body.innerText')
check('full page renders with status line', text.includes('car') && text.includes('camera') && text.includes('details'), JSON.stringify(text))
await sleep(1500)
check('battery voltage in the status line', (await evaluate('document.body.innerText')).includes('7.6 V'))
await sleep(500)
check('Wi-Fi signal in the status line', (await evaluate('document.querySelector(".status-line").innerText')).includes('Wi-Fi -50 dBm'),
    await evaluate('document.querySelector(".status-line").innerText'))
check('full page connects to the car', /green/.test(await evaluate('document.querySelector(".status-line span").className')))
check('no scales on the camera picture by default', await evaluate('document.querySelector("svg text") === null'))
// a plain 640x480 picture: the fake camera's stream sends broken frames on purpose, which Chrome gives up on
await evaluate(`(() => { const c = document.createElement('canvas'); c.width = 640; c.height = 480;
    document.querySelector('img').src = c.toDataURL('image/jpeg') })()`)
await evaluate('[...document.querySelectorAll("a")].find((a) => a.innerText === "scales").click()')
await sleep(2500)
const scaleTexts = await evaluate('[...document.querySelectorAll("svg text")].map((t) => t.textContent)')
check('scales: degrees along the top, pixels along the edges', Array.isArray(scaleTexts) && scaleTexts.includes('0°')
    && scaleTexts.includes('+20°') && scaleTexts.includes('-20°') && scaleTexts.includes('100'), JSON.stringify(scaleTexts))
check('scales: floor distances along the right edge (config car)', Array.isArray(scaleTexts)
    && ['10 cm', '20 cm', '50 cm'].every((t) => scaleTexts.includes(t)), JSON.stringify(scaleTexts))
await evaluate('[...document.querySelectorAll("a")].find((a) => a.innerText === "scales").click()')
await sleep(300)
check('scales off again (remembered in localStorage)', await evaluate('document.querySelector("svg text") === null && localStorage.getItem("scales") === "0"'))

let n = carCommands().length
await key('keyDown', 'ArrowUp', 38); await sleep(300)
await key('keyDown', 'ArrowLeft', 37); await sleep(300)
await key('keyUp', 'ArrowLeft', 37); await sleep(300)
await key('keyUp', 'ArrowUp', 38); await sleep(500)
check('arrow keys: forward, leftForward, forward, stop', JSON.stringify(dirs(since(n))) === '[1,5,1,9]', JSON.stringify(since(n)))

// joystick with the mouse: press in the centre, pull up, release
const rect = await evaluate('JSON.stringify(document.querySelector(".joystick-control > div").getBoundingClientRect())').then(JSON.parse)
const cx = rect.x + rect.width / 2, cy = rect.y + rect.height / 2
n = carCommands().length
await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x: cx, y: cy, button: 'left', clickCount: 1 })
for (let i = 1; i <= 10; i++) {
    await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: cx, y: cy - i * 15, button: 'left', buttons: 1 })
    await sleep(20)
}
await sleep(800)
let cmds = since(n)
const last = cmds.filter((c) => c.N === 102).at(-1)
check('joystick: soft start (≤ +20 per command), no repeats, ends at full speed', cmds.length >= 3 && cmds.length <= 12
    && rampOk(cmds) && noRepeats(cmds) && last.D1 === 1 && last.D2 === 120, JSON.stringify(cmds))
await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x: cx, y: cy - 150, button: 'left', clickCount: 1 })
await sleep(300)
check('joystick release stops', dirs(since(n)).at(-1) === 9)

// joystick pulled from full forward to full backward: stop, pause, then soft start backwards
n = carCommands().length
await cdp('Input.dispatchMouseEvent', { type: 'mousePressed', x: cx, y: cy, button: 'left', clickCount: 1 })
await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: cx, y: cy - 150, button: 'left', buttons: 1 })
await sleep(800)
await cdp('Input.dispatchMouseEvent', { type: 'mouseMoved', x: cx, y: cy + 150, button: 'left', buttons: 1 })
await sleep(1000)
await cdp('Input.dispatchMouseEvent', { type: 'mouseReleased', x: cx, y: cy + 150, button: 'left', clickCount: 1 })
await sleep(300)
const rev = sinceTimed(n).filter((c) => c.N === 102)
const iStop = rev.findIndex((c) => c.D1 === 9)
const firstBack = rev[iStop + 1]
check('reversal goes through stop and a pause, then ramps backwards',
    JSON.stringify(dirs(rev)) === '[1,9,2,9]' && firstBack && firstBack.D2 === 20 && firstBack.t - rev[iStop].t >= 0.18
    && rev.filter((c) => c.D1 === 2).at(-1).D2 === 120, JSON.stringify(rev))

// touch: start, move right, cancel (e.g. an incoming call)
n = carCommands().length
await cdp('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx, y: cy, id: 1 }] })
await sleep(100)
await cdp('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx + 100, y: cy, id: 1 }] })
await sleep(200)
await cdp('Input.dispatchTouchEvent', { type: 'touchCancel', touchPoints: [] })
await sleep(300)
check('touch: right, then cancel stops', dirs(since(n)).includes(4) && dirs(since(n)).at(-1) === 9, JSON.stringify(since(n)))

// key held while the window loses focus
n = carCommands().length
await key('keyDown', 'ArrowUp', 38); await sleep(200)
await evaluate('window.dispatchEvent(new Event("blur"))'); await sleep(300)
check('window blur while driving stops', JSON.stringify(dirs(since(n))) === '[1,9]', JSON.stringify(since(n)))
await key('keyUp', 'ArrowUp', 38); await sleep(200)

// pings stop reaching the server while the page keeps running (network trouble):
// the server's dead-man switch has to stop the car
await cdp('Network.enable')
n = carCommands().length
await key('keyDown', 'ArrowUp', 38); await sleep(200)
await cdp('Network.setBlockedURLs', { urls: ['*/api/ping', '*/api/send'] })
await sleep(2000)
cmds = since(n)
check('pings blocked: dead-man switch stops the car', JSON.stringify(cmds.at(-1)) === '{"N":100}'
    && cmds.slice(0, -1).every((c) => c.N === 102 && c.D1 === 1), JSON.stringify(cmds))
await cdp('Network.setBlockedURLs', { urls: [] })
await key('keyUp', 'ArrowUp', 38); await sleep(300)

// --- detail page ---------------------------------------------------------------
await cdp('Page.navigate', { url: `${APP}/detail` })
await sleep(2500)
n = carCommands().length
await evaluate('[...document.querySelectorAll("button")].find((b) => b.textContent === "Read").click()')
await sleep(2500)
check('line sensor requests sent with H', ['L', 'M', 'R'].every((s, i) => since(n).some((c) => c.N === 22 && c.D1 === i && c.H === `line_${s}`))
    && since(n).some((c) => c.N === 23 && c.H === 'lifted'), JSON.stringify(since(n)))
const detailText = await evaluate('document.body.innerText')
check('reply listed under "Received from the car"', detailText.includes('{line_M_161}'), JSON.stringify(detailText))
check('line sensor shown next to the buttons', detailText.includes('L 160 · M 161 · R 162 · on the ground'), JSON.stringify(detailText))
check('camera board status shown (brownout highlighted)', detailText.includes('last reset: brownout')
    && /text-red-500/.test(await evaluate('[...document.querySelectorAll("span")].find((e) => e.textContent === "brownout")?.className')))
check('JPEG quality selector shows the board\'s quality', await evaluate('document.querySelector("#quality").value') === '10')
await evaluate('const q = document.querySelector("#quality"); q.value = "6"; q.dispatchEvent(new Event("change"))')
await sleep(1500)
check('JPEG quality change sent to the camera board',
    readFileSync(FAKE_LOG, 'utf8').includes('var=quality&val=6') && await evaluate('document.querySelector("#quality").value') === '6')
check('no camera servo buttons', !(await evaluate('document.body.innerText')).includes('Camera servo'))
await evaluate('document.querySelector("input[type=range]").value = 200; document.querySelector("input[type=range]").dispatchEvent(new Event("input"))')
n = carCommands().length
await evaluate('[...document.querySelectorAll("button")].find((b) => b.textContent === "↑").click()')
await sleep(1500)
check('slider speed is a number in the command (ramped up to it)', Math.max(...since(n).map((c) => c.D2)) === 200
    && since(n).every((c) => typeof c.D2 === 'number'), JSON.stringify(since(n)))
await evaluate('[...document.querySelectorAll("button")].find((b) => b.textContent === "⏹").click()')
await sleep(300)
// (after this the headless tab stays "hidden", with timers throttled to 1/s, so it comes last on this page)
// tab frozen for a while (as phones do with background tabs): status polling must resume
await cdp('Page.setWebLifecycleState', { state: 'frozen' })
await sleep(7000)
await cdp('Page.setWebLifecycleState', { state: 'active' })
await sleep(500)
await evaluate('[...document.querySelectorAll("button")].find((b) => b.textContent === "Direct message:" ) ; document.querySelector("textarea").value')
n = carCommands().length
await evaluate('document.querySelector("textarea").value = \'{"N":23,"H":"afterfreeze"}\'; document.querySelector("textarea").dispatchEvent(new Event("input")); [...document.querySelectorAll("button")].find((b) => b.textContent === "Send").click()')
await sleep(4500)
check('after unfreeze: command sent and reply shown (polling resumed)',
    since(n).some((c) => c.H === 'afterfreeze') && (await evaluate('document.body.innerText')).includes('{afterfreeze_false}'), JSON.stringify(since(n)))
await evaluate('[...document.querySelectorAll("button")].find((b) => b.textContent === "⏹").click()')
await sleep(300)

await cdp('Page.navigate', { url: `${APP}/full` })
await sleep(1500)
check('/full redirects to /', (await evaluate('location.pathname')) === '/')

// closing the tab while driving: stop from the page or, at the latest, from the dead-man switch
n = carCommands().length
await key('keyDown', 'ArrowUp', 38); await sleep(300)
await fetch(`http://127.0.0.1:9333/json/close/${page.id}`)
await sleep(2000)
cmds = since(n)
check('tab closed while driving: car stopped', dirs(cmds)[0] === 1 && cmds.slice(1).some((c) => c.N === 100 || c.D1 === 9), JSON.stringify(cmds))

const relevant = errors.filter((e) => !/Failed to load resource|\[webpack-dev-server\]/.test(e))
check('no JavaScript errors', relevant.length === 0, relevant.join(' | '))

chrome.kill()
console.log(failures.length ? `\nFAILED: ${failures.join(', ')}` : '\nALL PASSED')
process.exit(failures.length ? 1 : 0)
