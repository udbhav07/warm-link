// Phone-only features (step 7): push registration and location that keeps flowing with the screen off. In a
// browser both fall back: no push (screens poll), and the standard geolocation API while the page is open.
import { Capacitor, registerPlugin } from '@capacitor/core'
import { PushNotifications } from '@capacitor/push-notifications'
import type { BackgroundGeolocationPlugin } from '@capacitor-community/background-geolocation'
import { api } from './api'

const native = Capacitor.isNativePlatform()
const BackgroundGeolocation = registerPlugin<BackgroundGeolocationPlugin>('BackgroundGeolocation')
let listening = false

/** After every login: ask for notification permission (Android 13+), then send the FCM token to the server. Each
 * login re-registers, so a phone that switches accounts stops getting the previous account's notices. */
export async function startPush(): Promise<void> {
  if (!native) return
  if (!listening) {
    listening = true
    await PushNotifications.addListener('registration', (t) => {
      api.registerDevice(t.value).catch(() => undefined) // the next login tries again
    })
  }
  let perm = await PushNotifications.checkPermissions()
  if (perm.receive === 'prompt') perm = await PushNotifications.requestPermissions()
  if (perm.receive === 'granted') await PushNotifications.register()
}

export type Fix = { point: { lat: number; lng: number }; accuracy: number }

/** Watch the position; returns a stop function. On the phone it runs as a foreground service with a notice. */
export function watchPosition(onFix: (f: Fix) => void, onError: (message: string) => void): () => void {
  if (!native) {
    if (!('geolocation' in navigator)) {
      onError('This device has no location. Use I’m here at each stop.')
      return () => undefined
    }
    const id = navigator.geolocation.watchPosition(
      (p) => onFix({ point: { lat: p.coords.latitude, lng: p.coords.longitude }, accuracy: p.coords.accuracy }),
      () => onError('We can’t see your location. Use I’m here at each stop.'),
      { enableHighAccuracy: true, maximumAge: 10_000 },
    )
    return () => navigator.geolocation.clearWatch(id)
  }
  let stopped = false
  const id = BackgroundGeolocation.addWatcher(
    {
      backgroundTitle: 'Warm Link trip in progress',
      backgroundMessage: 'Sending your location to Warm Link to check arrivals until the delivery is done.',
      requestPermissions: true,
      stale: false,
      distanceFilter: 10,
    },
    (loc, err) => {
      if (stopped) return
      if (err || !loc) {
        onError(err?.code === 'NOT_AUTHORIZED'
          ? 'Location is off for Warm Link. Allow it in Settings, or use I’m here at each stop.'
          : 'We can’t see your location. Use I’m here at each stop.')
        return
      }
      onFix({ point: { lat: loc.latitude, lng: loc.longitude }, accuracy: loc.accuracy })
    },
  )
  return () => {
    stopped = true
    id.then((watcherId) => BackgroundGeolocation.removeWatcher({ id: watcherId })).catch(() => undefined)
  }
}
