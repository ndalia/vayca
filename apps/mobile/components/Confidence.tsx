import { StyleSheet, Text, View } from 'react-native';
import type { ConfidenceLevel } from '@vayca/domain';

export function Confidence({ level }: { level: ConfidenceLevel }) {
  const label =
    level === 'confirmed' ? 'Confirmed' : level === 'likely' ? 'Likely' : 'Needs confirmation';
  return (
    <View
      style={[
        styles.base,
        level === 'uncertain' && styles.uncertain,
        level === 'likely' && styles.likely,
      ]}
    >
      <Text style={styles.text}>{label}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  base: {
    alignSelf: 'flex-start',
    borderLeftWidth: 2,
    borderLeftColor: '#5C6E59',
    paddingLeft: 7,
    paddingVertical: 3,
  },
  likely: { borderLeftColor: '#B9825E' },
  uncertain: { borderLeftColor: '#A6554D' },
  text: { color: '#6F766D', fontSize: 11, letterSpacing: 0.4 },
});
