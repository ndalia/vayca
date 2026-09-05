import {
  ActivityIndicator,
  Pressable,
  StyleSheet,
  Text,
  type GestureResponderEvent,
} from 'react-native';

export function Button({
  label,
  onPress,
  kind = 'primary',
  loading = false,
  disabled = false,
}: {
  label: string;
  onPress?: (event: GestureResponderEvent) => void;
  kind?: 'primary' | 'quiet' | 'outline';
  loading?: boolean;
  disabled?: boolean;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={label}
      onPress={onPress}
      disabled={disabled || loading}
      style={({ pressed }) => [
        styles.base,
        styles[kind],
        pressed && styles.pressed,
        disabled && styles.dim,
      ]}
    >
      {loading ? (
        <ActivityIndicator color={kind === 'primary' ? '#FCFAF3' : '#243129'} />
      ) : (
        <Text style={[styles.text, kind !== 'primary' && styles.textQuiet]}>{label}</Text>
      )}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  base: {
    minHeight: 50,
    paddingHorizontal: 18,
    justifyContent: 'center',
    alignItems: 'center',
    borderRadius: 26,
  },
  primary: { backgroundColor: '#243129' },
  quiet: { backgroundColor: 'transparent', paddingHorizontal: 4 },
  outline: { borderWidth: 1, borderColor: '#768075', backgroundColor: '#FCFAF3' },
  text: { color: '#FCFAF3', fontSize: 14, fontWeight: '700', letterSpacing: 0.2 },
  textQuiet: { color: '#243129' },
  pressed: { transform: [{ scale: 0.98 }] },
  dim: { opacity: 0.5 },
});
