import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

/**
 * Injects and verifies nonce="__NONCE__" on the inlined <script> and <style> tags
 * after vite-plugin-singlefile writes the output HTML. Fails the build if verification fails.
 */
function injectCspNonce(): Plugin {
  let resolvedOutDir = path.resolve(__dirname, 'dist');
  return {
    name: 'lane-inject-csp-nonce',
    apply: 'build',
    configResolved(config) {
      resolvedOutDir = path.resolve(config.root, config.build.outDir);
    },
    closeBundle() {
      const outPath = path.join(resolvedOutDir, 'index.html');
      if (!fs.existsSync(outPath)) {
        throw new Error(`CSP nonce plugin expected output file at ${outPath}`);
      }
      let html = fs.readFileSync(outPath, 'utf-8');
      html = html.replace(
        /<style(?![^>]*\bnonce=)([^>]*)>/gi,
        '<style nonce="__NONCE__"$1>',
      );
      html = html.replace(
        /<script(?=[^>]*\btype=["']module["'])(?![^>]*\bnonce=)([^>]*)>/gi,
        '<script nonce="__NONCE__"$1>',
      );

      // Verify exact top-level inline <script> and <style> tags carry nonce="__NONCE__"
      const scriptNonceMatches = html.match(/<script\s+nonce="__NONCE__"[^>]*>/gi) ?? [];
      const styleNonceMatches = html.match(/<style\s+nonce="__NONCE__"[^>]*>/gi) ?? [];
      if (scriptNonceMatches.length < 1 || styleNonceMatches.length < 1) {
        throw new Error(
          `CSP nonce verification failed: script=${scriptNonceMatches.length}, style=${styleNonceMatches.length}`,
        );
      }
      if (/<link\b[^>]*rel=["']stylesheet["']/i.test(html) || /<script\b[^>]*\bsrc=/i.test(html)) {
        throw new Error('Single-file verification failed: external script/stylesheet references remain');
      }

      fs.writeFileSync(outPath, html, 'utf-8');
    },
  };
}

export default defineConfig({
  plugins: [react(), viteSingleFile({ removeViteModuleLoader: true }), injectCspNonce()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  build: {
    target: 'safari16',
    outDir: 'dist',
    assetsInlineLimit: 100_000_000,
    cssCodeSplit: false,
    modulePreload: false,
    sourcemap: false,
    minify: 'esbuild',
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8787',
    },
  },
});
