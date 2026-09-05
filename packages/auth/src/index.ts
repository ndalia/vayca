export interface AuthUser {
  id: string;
  tenantId: string;
  profileId: string;
  email: string;
  displayName: string;
}

export interface AuthSession {
  id: string;
  userId: string;
  tenantId: string;
  expiresAt: string;
}

export interface AuthService {
  getSession(token: string | undefined): Promise<AuthSession | null>;
  revokeSession(sessionId: string): Promise<void>;
}

export const supportedAuthMethods = ['demo', 'magic_link', 'google', 'apple'] as const;
