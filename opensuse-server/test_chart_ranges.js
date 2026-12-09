const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const chartMocks = [];
let now = 0;
const context = vm.createContext({
    document: {
        addEventListener() {},
        getElementById() { return { getContext() {} }; }
    },
    performance: { now: () => now },
    Chart: class {
        constructor(_, { data, options }) {
            this.data = data;
            this.options = options;
            chartMocks.push(this);
        }
        isDatasetVisible(index) { return !this.data.datasets[index].hidden; }
        update() {}
    }
});

vm.runInContext(fs.readFileSync(path.join(__dirname, 'static/js/app.js'), 'utf8'), context);
const run = code => vm.runInContext(code, context);
run(`
    motionThreshold = 35;
    extremeImpactThreshold = 60;
    hrThresholdBpm = 115;
    initCharts();
`);

const [accelChart, hrChart] = chartMocks;
const accelY = accelChart.options.scales.y;
const hrY = hrChart.options.scales.y;
assert.equal(accelY.max, 70);
assert.equal(hrY.max, 185);

run('updateAccelChart(9.8, 0, 0, 9.8, 250); updateHrChart(245);');
assert.ok(accelY.max > 250);
assert.ok(hrY.max > 245);
assert.equal(accelChart.data.datasets[3].data.at(-1), 250);
assert.equal(hrChart.data.datasets[0].data.at(-1), 245);
const expandedMax = [accelY.max, hrY.max];

for (let i = 0; i < 49; i += 1) {
    now += 250;
    run('updateAccelChart(9.8, 0, 0, 9.8, 10); updateHrChart(72);');
}
assert.deepEqual([accelY.max, hrY.max], expandedMax);

now += 250;
run('updateAccelChart(9.8, 0, 0, 9.8, 10); updateHrChart(null);');
assert.ok(accelY.max < expandedMax[0] && accelY.max > 70);
assert.ok(hrY.max < expandedMax[1] && hrY.max > 185);
assert.equal(hrChart.data.datasets[0].data.at(-1), null);
const firstReduction = [accelY.max, hrY.max];
now += 250;
run('updateAccelChart(9.8, 0, 0, 9.8, 10); updateHrChart(72);');
assert.deepEqual([accelY.max, hrY.max], firstReduction);

for (let i = 0; i < 14; i += 1) {
    now += 500;
    run('updateAccelChart(9.8, 0, 0, 9.8, 10); updateHrChart(72);');
}
assert.equal(accelY.max, 70);
assert.equal(hrY.max, 185);

run('extremeImpactThreshold = 140; hrThresholdBpm = 220; updateThresholdLines();');
assert.ok(accelY.max > 140);
assert.ok(hrY.max > 220);

accelChart.data.datasets[4].hidden = false;
run('updateAccelChart(105, -105, 0, 0, 105);');
assert.ok(accelY.min < -105);
console.log('Chart range tests passed for raw peaks, threshold lines, gaps, headroom and gradual recovery.');
