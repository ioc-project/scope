/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';
import svgr from 'vite-plugin-svgr';
import path from 'path';

/** @type {import('vite').UserConfig} */
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd());
  process.env = { ...process.env, ...env };

  return {
    server: {
      port: parseInt(env.VITE_APP_CLIENT_PORT || ''),
      strictPort: true,
      open: true,
      proxy: {
        '/api/v1': {
          target: 'http://127.0.0.1:8088',
          changeOrigin: true
        }
      }
    },
    preview: {
      port: parseInt(process.env.VITE_APP_CLIENT_PORT || ''),
      strictPort: true
    },
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src')
      }
    },
    build: {
      chunkSizeWarningLimit: 1600,
      sourcemap: false
    },
    plugins: [react(), svgr()]
  };
});
