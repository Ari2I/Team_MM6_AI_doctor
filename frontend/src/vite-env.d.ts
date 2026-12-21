/// <reference types="vite/client" />
interface ImportMetaEnv {
  readonly VITE_AUTH_MODE?: 'basic' | 'accounts'
  readonly VITE_API_URL?: string
}
