import { Pressable, StyleSheet, Text, View } from 'react-native';
import { router } from 'expo-router';

export function Wordmark({ back = false }: { back?: boolean }) {
  return (
    <View style={styles.row}>
      {back ? (
        <Pressable onPress={() => router.back()} style={styles.back} accessibilityLabel="Go back">
          <Text style={styles.backText}>←</Text>
        </Pressable>
      ) : null}
      <Text style={styles.wordmark}>VAYCA</Text>
      <View style={styles.mark} accessibilityLabel="VAYCA mark" />
    </View>
  );
}

const styles = StyleSheet.create({
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    paddingHorizontal: 20,
    paddingTop: 10,
    paddingBottom: 14,
  },
  wordmark: { fontSize: 21, fontWeight: '500', letterSpacing: 4.2, color: '#243129' },
  mark: { width: 12, height: 12, borderRadius: 6, backgroundColor: '#B7654D' },
  back: { minWidth: 44, minHeight: 44, justifyContent: 'center' },
  backText: { fontSize: 25, color: '#243129' },
});
