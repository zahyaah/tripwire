import {defineConfig} from 'vite';

// One classic (non-module) script and one stylesheet, written into the Python package so
// `tripwire tau site` can copy them next to the pages. A classic script runs from file://, which
// an ES module script does not, so the site opens offline straight from disk. Library mode
// inlines the theme's font files into the stylesheet.
export default defineConfig({
  define: {'process.env.NODE_ENV': JSON.stringify('production')},
  oxc: {jsx: {runtime: 'automatic'}},
  build: {
    outDir: '../src/tripwire/report/static/tau_site',
    emptyOutDir: true,
    minify: true,
    rollupOptions: {
      // Astryx marks modules 'use client' for React Server Components; a client-only bundle
      // has no use for the directive, so the warning is noise here.
      onwarn(warning, warn) {
        if (warning.code !== 'MODULE_LEVEL_DIRECTIVE') warn(warning);
      },
    },
    lib: {
      entry: 'src/main.tsx',
      formats: ['iife'],
      name: 'TripwireTauSite',
      fileName: () => 'tau-site.js',
      cssFileName: 'tau-site',
    },
  },
});
