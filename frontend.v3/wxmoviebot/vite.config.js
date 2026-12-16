import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import federation from '@originjs/vite-plugin-federation'

export default defineConfig({
  plugins: [
    vue(),
    federation({
      name: 'wxmoviebot',
      filename: 'remoteEntry.js',
      exposes: {
        './Config': './src/components/Config.vue',
        './Page': './src/components/Config.vue',
      },
      shared: {
        vue: { requiredVersion: false, generate: false },
        vuetify: { requiredVersion: false, generate: false, singleton: true },
        'vuetify/styles': { requiredVersion: false, generate: false, singleton: true },
      },
      format: 'esm',
    }),
  ],
  build: {
    target: 'esnext',
    minify: 'terser',
    cssCodeSplit: true,
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      output: {
        manualChunks: (id) => {
          if (!id.includes('node_modules')) return
          if (id.includes('vuetify')) return 'vuetify'
          if (id.includes('vue')) return 'vue-vendor'
          return 'vendor'
        },
      },
    },
  },
  css: {
    postcss: {
      plugins: [
        {
          postcssPlugin: 'internal:charset-removal',
          AtRule: {
            charset: (atRule) => {
              if (atRule.name === 'charset') atRule.remove()
            },
          },
        },
        ...(process.env.NODE_ENV !== 'development'
          ? [
              {
                postcssPlugin: 'vuetify-filter',
                Root(root) {
                  root.walkRules((rule) => {
                    if (rule.selector && (rule.selector.includes('.v-') || rule.selector.includes('.mdi-'))) {
                      rule.remove()
                    }
                  })
                },
              },
            ]
          : []),
      ],
    },
  },
  server: { port: 5003, cors: true, origin: 'http://localhost:5003' },
})
