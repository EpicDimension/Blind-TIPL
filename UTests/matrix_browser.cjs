// Drive the actual matrix editor and report the results delivered by its worker.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');

async function run(layers) {
    const browser = await chromium.launch({channel: process.env.PLAYWRIGHT_CHROMIUM_CHANNEL});
    try {
        const page = await browser.newPage();
        await page.addInitScript(() => {
            const BrowserWorker = window.Worker;
            window.Worker = class extends BrowserWorker {
                constructor(...args) {
                    super(...args);
                    const answers = window.matrixAnswers = [];
                    this.addEventListener('message', ({data}) => {
                        if (data.type === 'result') answers.push(data);
                    });
                }
            };
        });
        await page.goto(pathToFileURL(join(__dirname, '..', 'matrix.html')).href);
        await page.locator('#size').fill(String(layers[0].matrix.length));
        for (let index = layers.length - 1; index >= 0; --index) {
            const layer = layers[index];
            if (index < layers.length - 1) {
                await page.locator('#add').click();
                await page.locator('#expr').fill(layer.condition);
            }
            for (const [i, row] of layer.matrix.entries()) {
                for (const [j, value] of row.entries()) {
                    await page.locator('[data-row="' + i + '"][data-col="' + j + '"]').fill(value);
                }
            }
        }
        await page.waitForFunction(() => document.querySelector('#status').classList.contains('done'));
        const answers = await page.evaluate(() => window.matrixAnswers);
        assert.equal(await page.locator('#pid').inputValue(), answers.at(-1).pid);
        assert.match(await page.locator('#status').textContent(), /en esta clase/i);
        await page.getByText('Qué programas se comparan').click();
        assert.match(await page.locator('details[open]').innerText(), /coeficiente negativo/);
        console.log(JSON.stringify(answers));
    } finally {
        await browser.close();
    }
}

run(JSON.parse(readFileSync(0, 'utf8'))).catch(error => {
    console.error(error);
    process.exitCode = 1;
});
