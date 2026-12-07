const fs = require('node:fs');
const path = require('node:path');

const root = path.resolve(__dirname, '..');
const destination = path.join(root, 'frontend/assets');
fs.mkdirSync(destination, { recursive: true });
const assets = {
    'vue.global.prod.js': 'vue/dist/vue.global.prod.js',
    'element-plus.css': 'element-plus/dist/index.css',
    'element-plus.min.js': 'element-plus/dist/index.full.min.js',
    'icons-vue.min.js': '@element-plus/icons-vue/dist/index.iife.min.js',
    'echarts.min.js': 'echarts/dist/echarts.min.js',
};

for (const [name, source] of Object.entries(assets)) {
    fs.copyFileSync(path.join(root, 'node_modules', source), path.join(destination, name));
}
