import type { CapacitorConfig } from '@capacitor/cli';

const config: CapacitorConfig = {
  appId: 'org.warmlink.app',
  appName: 'Warm Link',
  webDir: 'dist',
  // Background location (step 7): the legacy bridge keeps updates flowing after 5 min in the background, and native
  // HTTP avoids Android throttling WebView requests then (background-geolocation README).
  android: { useLegacyBridge: true },
  plugins: {
    CapacitorHttp: { enabled: true },
    PushNotifications: { presentationOptions: ['alert', 'sound'] },
  },
};

export default config;
