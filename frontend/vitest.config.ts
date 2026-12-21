import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  envDir: false,
  plugins: [react()],
  test: {
    environment: 'jsdom',
    include: ['tests/**/*.test.{ts,tsx}'],
    env: { VITE_AUTH_MODE: 'accounts' },
    unstubGlobals: true,
    restoreMocks: true,
  },
})
