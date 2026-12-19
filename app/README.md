# Warm Link app

One web app for all four roles, wrapped with Capacitor for the Android build (background location, push).

```sh
npm install
npm run dev       # local web app
npm run build     # dist/, which Capacitor copies into the native project
```

Android (needs Android Studio and the SDK):

```sh
npx cap add android   # once
npx cap sync android  # after each build
npx cap open android
```

API shapes come from `backend/src/warmlink/shared/api.py` (see `docs/internal/CONTRACTS.md`). JSON fields are camelCase.
