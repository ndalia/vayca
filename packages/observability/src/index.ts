export interface Logger {
  info(message: string, fields?: Record<string, unknown>): void;
  warn(message: string, fields?: Record<string, unknown>): void;
  error(message: string, fields?: Record<string, unknown>): void;
}

const redact = (fields: Record<string, unknown> = {}) => {
  const secretPattern = /token|secret|cookie|signed|authorization|api[-_]?key/i;
  return Object.fromEntries(
    Object.entries(fields).map(([key, value]) => [
      key,
      secretPattern.test(key) ? '[REDACTED]' : value,
    ]),
  );
};

export function consoleLogger(): Logger {
  return {
    info: (message, fields) =>
      console.info(JSON.stringify({ level: 'info', message, ...redact(fields) })),
    warn: (message, fields) =>
      console.warn(JSON.stringify({ level: 'warn', message, ...redact(fields) })),
    error: (message, fields) =>
      console.error(JSON.stringify({ level: 'error', message, ...redact(fields) })),
  };
}
