export const colors = {
  paper: '#F3EFE5',
  paperRaised: '#FCFAF3',
  ink: '#243129',
  nearBlack: '#111812',
  cobalt: '#B7654D',
  periwinkle: '#D6A38B',
  sand: '#B9825E',
  paleSand: '#E8DED0',
  stone: '#D9DED5',
  muted: '#6F766D',
  error: '#A6554D',
  success: '#5C6E59',
} as const;

export const spacing = {
  xs: 4,
  sm: 8,
  md: 16,
  lg: 24,
  xl: 40,
  xxl: 64,
} as const;

export const radii = {
  sm: 8,
  md: 14,
  lg: 20,
} as const;

export type ColorToken = keyof typeof colors;
