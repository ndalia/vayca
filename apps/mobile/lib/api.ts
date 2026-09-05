import * as SecureStore from 'expo-secure-store';

export const API_URL = process.env.EXPO_PUBLIC_API_URL ?? 'http://localhost:4000';
const SESSION_KEY = 'vayca.session';
let memoryToken: string | null = null;

export async function getSessionToken(): Promise<string | null> {
  if (memoryToken) return memoryToken;
  try {
    memoryToken = await SecureStore.getItemAsync(SESSION_KEY);
  } catch {
    memoryToken = null;
  }
  return memoryToken;
}

export async function setSessionToken(token: string | null): Promise<void> {
  memoryToken = token;
  try {
    if (token) await SecureStore.setItemAsync(SESSION_KEY, token);
    else await SecureStore.deleteItemAsync(SESSION_KEY);
  } catch {
    // Web preview and restricted devices can fall back to this process-local token.
  }
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = await getSessionToken();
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

export async function logout(): Promise<void> {
  try {
    await apiRequest('/v1/auth/logout', { method: 'POST' });
  } finally {
    await setSessionToken(null);
  }
}

export async function getCurrentUser(): Promise<AccountIdentity> {
  const result = await apiRequest<{ user: AccountIdentity }>('/v1/me');
  return result.user;
}
