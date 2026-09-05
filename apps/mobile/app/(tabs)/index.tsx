import { router } from 'expo-router';
import { StyleSheet, Text, View } from 'react-native';
import { Button } from '../../components/Button';
import { Screen, SectionHeading } from '../../components/Screen';
import { Wordmark } from '../../components/Wordmark';
import { useWorkflowStore } from '../../lib/store';

export default function HomeScreen() {
  const account = useWorkflowStore((state) => state.account);

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark />
      <View style={styles.greeting}>
        <Text style={styles.eyebrow}>YOUR PRIVATE WORKBENCH</Text>
        <Text style={styles.greetingTitle}>
          Ready when you are{account?.displayName ? `, ${account.displayName.split(' ')[0]}` : ''}.
        </Text>
      </View>
      <View style={styles.hero}>
        <Text style={styles.heroMark}>✦</Text>
        <Text style={styles.heroTitle}>Your trips start{`\n`}with your photos.</Text>
        <Text style={styles.heroBody}>
          VAYCA reads dates and location metadata from the photos you choose, then groups them into
          real days and places.
        </Text>
      </View>
      <View style={styles.actions}>
        <Button label="Scan my camera roll" onPress={() => router.push('/import')} />
        <Button
          label="Choose photos manually"
          kind="outline"
          onPress={() => router.push('/import?manual=1')}
        />
      </View>
      <View style={styles.section}>
        <SectionHeading eyebrow="YOUR FIRST SCAN" title="Nothing here yet." />
        <Text style={styles.helper}>
          Once you scan, your private draft will appear here with a trip ID, your user ID, and the
          location trail VAYCA found.
        </Text>
      </View>
      <View style={styles.note}>
        <View style={styles.noteIcon}>
          <Text style={styles.noteIconText}>⌁</Text>
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.noteTitle}>Private by default.</Text>
          <Text style={styles.noteBody}>
            Photos stay on this phone during discovery. You choose what to attach and what to share.
          </Text>
        </View>
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 20, gap: 24 },
  greeting: { paddingTop: 8 },
  eyebrow: { color: '#6F766D', fontSize: 10, fontWeight: '700', letterSpacing: 1.4 },
  greetingTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 24, marginTop: 6 },
  hero: { backgroundColor: '#E2E8DD', padding: 22, gap: 10 },
  heroMark: { color: '#B7654D', fontSize: 32 },
  heroTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 36, lineHeight: 38 },
  heroBody: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 3 },
  actions: { gap: 6 },
  section: { gap: 14 },
  helper: { color: '#6F766D', fontSize: 13, lineHeight: 19, marginTop: -4 },
  note: {
    borderTopWidth: 1,
    borderTopColor: '#D9DED5',
    paddingTop: 14,
    flexDirection: 'row',
    gap: 14,
    alignItems: 'center',
  },
  noteIcon: {
    width: 66,
    height: 66,
    borderRadius: 3,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
  },
  noteIconText: { color: '#B7654D', fontSize: 26 },
  noteTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 18 },
  noteBody: { color: '#6F766D', fontSize: 12, lineHeight: 17, marginTop: 4 },
});
