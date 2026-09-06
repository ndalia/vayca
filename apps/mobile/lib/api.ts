import * as SecureStore from 'expo-secure-store';
import { queryClient } from './query-client';
import { useWorkflowStore } from './store';

export const API_URL = process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:4000';
const SESSION_KEY = 'vayca.session';
let memoryToken: string | null = null;
let sessionLoaded = false;
let sessionRevision = 0;
let sessionWrite: Promise<void> = Promise.resolve();

export async function getSessionToken(): Promise<string | null> {
  if (sessionLoaded) return memoryToken;
  const revision = sessionRevision;
  try {
    const stored = await SecureStore.getItemAsync(SESSION_KEY);
    if (revision === sessionRevision) memoryToken = stored;
  } catch {
    if (revision === sessionRevision) memoryToken = null;
  }
  sessionLoaded = true;
  return memoryToken;
}

export async function setSessionToken(token: string | null): Promise<void> {
  if (token !== memoryToken || token === null) {
    sessionRevision += 1;
    void queryClient.cancelQueries();
    queryClient.clear();
    useWorkflowStore.getState().reset();
  }
  memoryToken = token;
  sessionLoaded = true;
  sessionWrite = sessionWrite.then(async () => {
    try {
      if (token) await SecureStore.setItemAsync(SESSION_KEY, token);
      else await SecureStore.deleteItemAsync(SESSION_KEY);
    } catch {
      // Restricted previews remain process-local; never reload an old token this session.
    }
  });
  await sessionWrite;
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const revision = sessionRevision;
  const token = await getSessionToken();
  if (revision !== sessionRevision) throw new Error('Session changed; please try again.');
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: {
        ...(init.body ? { 'content-type': 'application/json' } : {}),
        ...(token ? { authorization: `Bearer ${token}` } : {}),
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new Error(
      API_URL.includes('localhost') || API_URL.includes('127.0.0.1')
        ? 'VAYCA is pointing at localhost. Start the app with your Mac LAN API address.'
        : `Could not reach the VAYCA server at ${API_URL}. Keep the API running on the same Wi-Fi network.`,
    );
  }
  const body = (await response.json().catch(() => ({}))) as T & { error?: { message?: string } };
  if (revision !== sessionRevision) throw new Error('Session changed; please try again.');
  if (response.status === 401) await setSessionToken(null);
  if (!response.ok) throw new Error(body.error?.message ?? `Request failed (${response.status})`);
  return body;
}

export interface AccountIdentity {
  id: string;
  profileId: string;
  tenantId: string;
  username: string;
  displayName: string;
  email: string;
  bio: string;
  avatarUrl: string;
}

export async function createLocalAccount(input: {
  email: string;
  username: string;
  displayName: string;
  password: string;
}): Promise<{ token: string; user: AccountIdentity }> {
  const result = await apiRequest<{ token: string; user: AccountIdentity }>('/v1/auth/account', {
    method: 'POST',
    body: JSON.stringify(input),
  });
  await setSessionToken(result.token);
  return result;
}

export async function loginLocalAccount(input: {
  email: string;
  password: string;
}): Promise<{ token: string; user: AccountIdentity }> {
  const result = await apiRequest<{ token: string; user: AccountIdentity }>('/v1/auth/login', {
    method: 'POST',
    body: JSON.stringify(input),
  });
  await setSessionToken(result.token);
  return result;
}

export async function logout(): Promise<boolean> {
  const revision = sessionRevision;
  try {
    await apiRequest('/v1/auth/logout', { method: 'POST' });
  } catch {
    // Local logout must also work offline; never clear a newer session.
  }
  if (revision !== sessionRevision) return memoryToken === null;
  await setSessionToken(null);
  return true;
}

export async function getCurrentUser(): Promise<AccountIdentity> {
  const result = await apiRequest<{ user: AccountIdentity }>('/v1/me');
  return result.user;
}
