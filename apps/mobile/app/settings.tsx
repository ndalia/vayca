import { router } from 'expo-router';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Screen } from '../components/Screen';
import { Wordmark } from '../components/Wordmark';
import { logout } from '../lib/api';
import { useWorkflowStore } from '../lib/store';

const rows = [
  ['Photo permissions', 'Manage what VAYCA can see on this device.'],
  ['Private by default', 'New trips never publish automatically.'],
  ['Delete drafts', 'Remove a draft and its private source assets.'],
  ['Delete account', 'Account deletion and data removal are supported in the hosted app.'],
];

export default function SettingsScreen() {
  const reset = useWorkflowStore((state) => state.reset);

  async function signOut() {
    await logout().catch(() => undefined);
    reset();
    router.replace('/');
  }

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>SETTINGS & PRIVACY</Text>
        <Text style={styles.title}>Keep the boundary{`\n`}clear.</Text>
        <Text style={styles.body}>
          The choices here are about what leaves your device and who can see a published trip.
        </Text>
      </View>
      <View style={styles.list}>
        {rows.map(([title, detail]) => (
          <Pressable key={title} style={styles.row} onPress={() => undefined}>
            <View style={{ flex: 1 }}>
              <Text style={styles.rowTitle}>{title}</Text>
              <Text style={styles.rowDetail}>{detail}</Text>
            </View>
            <Text style={styles.arrow}>↗</Text>
          </Pressable>
        ))}
      </View>
      <Text style={styles.version}>
        VAYCA mobile beta{`\n`}No provider secrets are stored in the app.
      </Text>
      <Pressable onPress={signOut}>
        <Text style={styles.exit}>Log out</Text>
      </Pressable>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 24 },
  heading: { paddingHorizontal: 20, paddingTop: 16 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.4,
    fontWeight: '700',
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 39, lineHeight: 41 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 14 },
  list: { borderTopWidth: 1, borderTopColor: '#D9DED5' },
  row: {
    flexDirection: 'row',
    gap: 16,
    paddingHorizontal: 20,
    paddingVertical: 16,
    borderBottomWidth: 1,
    borderBottomColor: '#D9DED5',
  },
  rowTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 19 },
  rowDetail: { color: '#6F766D', fontSize: 12, lineHeight: 17, marginTop: 5 },
  arrow: { color: '#B7654D', fontSize: 18 },
  version: {
    color: '#9EA69C',
    fontFamily: 'monospace',
    fontSize: 10,
    lineHeight: 16,
    paddingHorizontal: 20,
  },
  exit: { color: '#A6554D', textAlign: 'center', fontSize: 13, paddingVertical: 12 },
});
