const baseConfig = require('./_base.js');
const { merge } = require('webpack-merge');

// DEV_PORT / API_PORT let a second instance (the browser test) run next to the usual one
module.exports = merge(baseConfig, {
    mode: 'development',
    devServer: {
        historyApiFallback: {
            disableDotRule: true
        },
        open: true,
        liveReload: true,
        hot: false,
        port: Number(process.env.DEV_PORT) || 8000,
        allowedHosts: "all",
        proxy: [{
            context: ['/api'],
            target: {
                host: "localhost",
                protocol: 'http:',
                port: Number(process.env.API_PORT) || 8888
            },
            pathRewrite: {
                '^/api': ''
            }
        }],
    },
    devtool: 'source-map',
    output: {
        publicPath: '/'
    },
});
