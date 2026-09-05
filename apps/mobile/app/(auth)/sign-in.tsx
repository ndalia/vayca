import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { Button } from '../../components/Button';
import { Screen } from '../../components/Screen';
import { Wordmark } from '../../components/Wordmark';
import { createLocalAccount, getCurrentUser, loginLocalAccount } from '../../lib/api';
import { useWorkflowStore } from '../../lib/store';

export default function SignInScreen() {
  const { mode } = useLocalSearchParams<{ mode?: string }>();
  const setAccount = useWorkflowStore((state) => state.setAccount);
  const [login, setLogin] = useState(mode === 'login');
  const [displayName, setDisplayName] = useState('');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void getCurrentUser()
      .then((user) => {
        if (active) {
          setAccount(user);
          router.replace('/(tabs)');
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [setAccount]);

  async function submit() {
    setBusy(true);
    setErrorMessage(null);
    try {
      const result = login
        ? await loginLocalAccount({ email: email.trim(), password })
        : await createLocalAccount({
            displayName: displayName.trim(),
            username: username.trim(),
            email: email.trim(),
            password,
          });
      setAccount(result.user);
      router.replace(login ? '/(tabs)' : '/import?scan=1');
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : 'Could not access your account.');
    } finally {
      setBusy(false);
    }
  }

  const canSubmit =
    email.trim().includes('@') &&
    password.length >= 8 &&
    (login || (displayName.trim().length > 0 && username.trim().length > 0));

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark />
      <View style={styles.intro}>
        <Text style={styles.eyebrow}>{login ? 'WELCOME BACK' : 'YOUR ACCOUNT'}</Text>
        <Text style={styles.title}>
          {login ? 'Log back into VAYCA.' : 'Start with your own photos.'}
        </Text>
        <Text style={styles.body}>
          {login
            ? 'Your account keeps your profile, tenant, trips, and private drafts connected.'
            : 'Create an account, then VAYCA will ask for photo access and scan your camera roll on this phone.'}
        </Text>
      </View>
      <View style={styles.switcher}>
        <Pressable
          onPress={() => {
            setLogin(false);
            setErrorMessage(null);
          }}
          style={[styles.switch, !login && styles.switchActive]}
          accessibilityRole="tab"
          accessibilityState={{ selected: !login }}
        >
          <Text style={[styles.switchText, !login && styles.switchTextActive]}>Create account</Text>
        </Pressable>
        <Pressable
          onPress={() => {
            setLogin(true);
            setErrorMessage(null);
          }}
          style={[styles.switch, login && styles.switchActive]}
          accessibilityRole="tab"
          accessibilityState={{ selected: login }}
        >
          <Text style={[styles.switchText, login && styles.switchTextActive]}>Log in</Text>
        </Pressable>
      </View>
      <View style={styles.form}>
        {!login ? (
          <>
            <Text style={styles.label}>Your name</Text>
            <TextInput
              value={displayName}
              onChangeText={setDisplayName}
              placeholder="Your name"
              placeholderTextColor="#9EA69C"
              autoCapitalize="words"
              style={styles.input}
            />
            <Text style={styles.label}>Username</Text>
            <TextInput
              value={username}
              onChangeText={setUsername}
              placeholder="yourname"
              placeholderTextColor="#9EA69C"
              autoCapitalize="none"
              autoCorrect={false}
              style={styles.input}
            />
          </>
        ) : null}
        <Text style={styles.label}>Email address</Text>
        <TextInput
          value={email}
          onChangeText={setEmail}
          placeholder="you@example.com"
          placeholderTextColor="#9EA69C"
          keyboardType="email-address"
          autoCapitalize="none"
          autoCorrect={false}
          style={styles.input}
        />
        <Text style={styles.label}>Password</Text>
        <TextInput
          value={password}
          onChangeText={setPassword}
          placeholder="At least 8 characters"
          placeholderTextColor="#9EA69C"
          secureTextEntry
          autoCapitalize="none"
          style={styles.input}
        />
        <Button
          label={login ? 'Log in' : 'Create account and scan'}
          onPress={submit}
          loading={busy}
          disabled={!canSubmit}
        />
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      {!login ? (
        <Text style={styles.note}>
          New accounts start empty. Your IDs are created together: user, profile, tenant, and later
          each trip.
        </Text>
      ) : null}
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 22 },
  intro: { paddingHorizontal: 20, paddingTop: 24 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 11,
    fontWeight: '700',
    letterSpacing: 1.5,
    marginBottom: 14,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 41 },
  body: { color: '#6F766D', fontSize: 15, lineHeight: 22, marginTop: 14 },
  switcher: {
    flexDirection: 'row',
    marginHorizontal: 20,
    borderBottomWidth: 1,
    borderBottomColor: '#D9DED5',
  },
  switch: {
    minHeight: 42,
    justifyContent: 'center',
    marginRight: 24,
    borderBottomWidth: 2,
    borderBottomColor: 'transparent',
  },
  switchActive: { borderBottomColor: '#B7654D' },
  switchText: { color: '#6F766D', fontSize: 13 },
  switchTextActive: { color: '#243129', fontWeight: '700' },
  form: { gap: 9, paddingHorizontal: 20 },
  label: { color: '#243129', fontSize: 12, fontWeight: '700', marginTop: 3 },
  input: {
    borderBottomWidth: 1,
    borderBottomColor: '#243129',
    minHeight: 44,
    color: '#243129',
    fontSize: 16,
    marginBottom: 5,
  },
  error: { color: '#A6554D', fontSize: 12, lineHeight: 18, paddingHorizontal: 20 },
  note: {
    color: '#6F766D',
    fontSize: 11,
    lineHeight: 16,
    textAlign: 'center',
    paddingHorizontal: 24,
  },
});
