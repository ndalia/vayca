import { Image } from 'expo-image';
import { router } from 'expo-router';
import { useQuery } from '@tanstack/react-query';
import { StyleSheet, Text, View } from 'react-native';
import type { TripDraft } from '@vayca/domain';
import { Button } from '../../components/Button';
import { Screen, SectionHeading } from '../../components/Screen';
import { TripDossier } from '../../components/TripDossier';
import { Wordmark } from '../../components/Wordmark';
import { apiRequest, type AccountIdentity } from '../../lib/api';
import { useWorkflowStore } from '../../lib/store';

export default function YouScreen() {
  const account = useWorkflowStore((state) => state.account);
  const profileQuery = useQuery({
    queryKey: ['me'],
    queryFn: () => apiRequest<{ user: AccountIdentity }>('/v1/me'),
    retry: false,
  });
  const tripsQuery = useQuery({
    queryKey: ['trips'],
    queryFn: async () => (await apiRequest<{ items: TripDraft[] }>('/v1/trips')).items ?? [],
    retry: false,
  });
  const identity = profileQuery.data?.user ?? account;
  const drafts = (tripsQuery.data ?? []).filter((trip) => trip.status !== 'published');

  if (!identity)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark />
        <Text style={styles.emptyTitle}>Sign in to see your account.</Text>
        <Button label="Log in" onPress={() => router.replace('/(auth)/sign-in?mode=login')} />
      </Screen>
    );

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark />
      <View style={styles.profile}>
        {identity.avatarUrl ? (
          <Image
            source={{ uri: identity.avatarUrl }}
            style={styles.avatar}
            contentFit="cover"
            accessibilityLabel={`${identity.displayName} profile photo`}
          />
        ) : (
          <View style={styles.avatarPlaceholder}>
            <Text style={styles.avatarLetter}>{identity.displayName[0] ?? '?'}</Text>
          </View>
        )}
        <View style={{ flex: 1 }}>
          <Text style={styles.name}>{identity.displayName}</Text>
          <Text style={styles.handle}>@{identity.username}</Text>
          <Text style={styles.bio}>{identity.bio}</Text>
        </View>
      </View>
      <View style={styles.stats}>
        <View>
          <Text style={styles.number}>0</Text>
          <Text style={styles.label}>published trips</Text>
        </View>
        <View>
          <Text style={styles.number}>0</Text>
          <Text style={styles.label}>following</Text>
        </View>
        <View>
          <Text style={styles.number}>0</Text>
          <Text style={styles.label}>saved</Text>
        </View>
      </View>
      <View style={styles.section}>
        <SectionHeading eyebrow="YOUR WORKBENCH" title="Private drafts" />
        {drafts.length ? (
          drafts.map((trip) => (
            <TripDossier
              key={trip.id}
              trip={trip}
              onPress={() =>
                router.push({
                  pathname: trip.status === 'processing' ? '/reconstruct' : '/review',
                  params: { tripId: trip.id },
                })
              }
            />
          ))
        ) : (
          <View style={styles.empty}>
            <Text style={styles.emptyTitle}>Your first trip belongs here.</Text>
            <Text style={styles.bio}>
              Scan your camera roll and VAYCA will build a private draft.
            </Text>
          </View>
        )}
      </View>
      <View style={styles.links}>
        <Button label="Scan my camera roll" onPress={() => router.push('/import')} />
        <Button label="Saved trips" kind="outline" onPress={() => router.push('/saved')} />
        <Button label="Settings & privacy" kind="quiet" onPress={() => router.push('/settings')} />
      </View>
      <View style={styles.identityBlock}>
        <Text style={styles.identityLabel}>ACCOUNT ID</Text>
        <Text style={styles.identityValue}>{identity.id}</Text>
        <Text style={styles.identityLabel}>PROFILE ID</Text>
        <Text style={styles.identityValue}>{identity.profileId}</Text>
        <Text style={styles.identityLabel}>TENANT ID</Text>
        <Text style={styles.identityValue}>{identity.tenantId}</Text>
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 20, gap: 26 },
  profile: { flexDirection: 'row', gap: 16, alignItems: 'center', paddingTop: 8 },
  avatar: { width: 84, height: 84, borderRadius: 42, backgroundColor: '#D9DED5' },
  avatarPlaceholder: {
    width: 84,
    height: 84,
    borderRadius: 42,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
  },
  avatarLetter: { color: '#B7654D', fontFamily: 'Georgia', fontSize: 34 },
  name: { color: '#243129', fontFamily: 'Georgia', fontSize: 26 },
  handle: { color: '#B7654D', fontSize: 12, marginTop: 4 },
  bio: { color: '#6F766D', fontSize: 13, lineHeight: 18, marginTop: 9 },
  stats: {
    flexDirection: 'row',
    gap: 28,
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 14,
  },
  number: { color: '#243129', fontFamily: 'Georgia', fontSize: 23 },
  label: { color: '#6F766D', fontSize: 10, marginTop: 3 },
  section: { gap: 14 },
  empty: { borderWidth: 1, borderColor: '#D9DED5', padding: 16, gap: 3 },
  emptyTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 20 },
  links: { gap: 2 },
  identityBlock: { borderTopWidth: 1, borderTopColor: '#D9DED5', paddingTop: 16, gap: 5 },
  identityLabel: { color: '#9EA69C', fontSize: 9, letterSpacing: 1.2, marginTop: 7 },
  identityValue: { color: '#6F766D', fontSize: 11, fontFamily: 'monospace' },
});
