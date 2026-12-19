import react from '@vitejs/plugin-react'
import { existsSync, readFileSync } from 'node:fs'
import { defineConfig } from 'vite'

// Backend endpoints come from `cdk deploy --outputs-file app/cdk-outputs.json`. Without it (CI) the app still builds.
const outputs = existsSync('cdk-outputs.json')
  ? (JSON.parse(readFileSync('cdk-outputs.json', 'utf8'))['WarmLink-dev'] ?? {})
  : {}

export default defineConfig({
  plugins: [react()],
  define: {
    __API_URL__: JSON.stringify(outputs.ApiUrl ?? ''),
    __USER_POOL_CLIENT_ID__: JSON.stringify(outputs.UserPoolClientId ?? ''),
    __REGION__: JSON.stringify('ap-south-1'),
  },
})
