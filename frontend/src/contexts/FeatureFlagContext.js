import { createContext, useContext, useState, useEffect, useCallback, useRef } from 'react';
import apiClient from '../lib/apiClient';

const FeatureFlagContext = createContext({
  enabled: [],
  loaded: false,
  isEnabled: () => true,
  reload: () => {},
});

export function FeatureFlagProvider({ children }) {
  const [enabled, setEnabled] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const loadedOnce = useRef(false);
  const loadFailed = useRef(false);

  const load = useCallback(async () => {
    try {
      const res = await apiClient.get('/platform/features/public');
      setEnabled(Array.isArray(res.data?.enabled) ? res.data.enabled : []);
      loadFailed.current = false;
      loadedOnce.current = true;
    } catch {
      if (!loadedOnce.current) {
        setEnabled([]);
        loadFailed.current = true;
        loadedOnce.current = true;
      }
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const isEnabled = useCallback(
    (key) => {
      if (!key) return true;
      // Fail-open only before first successful fetch or if the network call failed;
      // a valid empty list from the server must be respected.
      if (!loadedOnce.current || loadFailed.current) return true;
      return enabled.includes(key);
    },
    [enabled]
  );

  return (
    <FeatureFlagContext.Provider value={{ enabled, loaded, isEnabled, reload: load }}>
      {children}
    </FeatureFlagContext.Provider>
  );
}

export function useFeatureFlags() {
  return useContext(FeatureFlagContext);
}

export function useFeatureFlag(key) {
  const { isEnabled } = useContext(FeatureFlagContext);
  return isEnabled(key);
}
