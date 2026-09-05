import { StyleSheet, Text, View } from 'react-native';
import { Screen } from '../components/Screen';
import { Wordmark } from '../components/Wordmark';

export default function SavedTripsScreen() {
  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>YOUR SAVES</Text>
        <Text style={styles.title}>Trips to keep{`\n`}within reach.</Text>
        <Text style={styles.body}>
          You have no saved trips yet. Shared trips will appear here when you save one.
        </Text>
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 20, gap: 24 },
  heading: { paddingTop: 16 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.4,
    fontWeight: '700',
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 40 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 14 },
});
