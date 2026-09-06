import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { Button } from '../../components/Button';
import { Screen } from '../../components/Screen';
import { TripDossier } from '../../components/TripDossier';
import { Wordmark } from '../../components/Wordmark';
import { apiRequest } from '../../lib/api';
import type { PublicProfile, PublicTrip } from '@vayca/domain';

export default function ProfileScreen() {
  const { username } = useLocalSearchParams<{ username: string }>();
  const [profile, setProfile] = useState<PublicProfile | null>(null);
  const [trips, setTrips] = useState<PublicTrip[]>([]);
  const [following, setFollowing] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!username) return;
    apiRequest<{ profile: PublicProfile; trips: PublicTrip[] }>(`/v1/public/users/${username}`)
      .then((result) => {
        setProfile(result.profile);
        setTrips(result.trips);
      })
      .catch((error) =>
        setErrorMessage(error instanceof Error ? error.message : 'Profile not found.'),
      );
  }, [username]);

  if (!profile)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark back />
        <Text style={styles.name}>{errorMessage ?? 'Loading profile.'}</Text>
      </Screen>
    );

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.profile}>
        <View style={styles.avatarPlaceholder}>
          <Text style={styles.avatarLetter}>{profile.displayName[0] ?? '?'}</Text>
        </View>
        <Text style={styles.name}>{profile.displayName}</Text>
        <Text style={styles.handle}>@{profile.username}</Text>
        <Text style={styles.bio}>{profile.bio}</Text>
        <Button
          label={following ? 'Following' : 'Follow'}
          kind={following ? 'outline' : 'primary'}
          onPress={async () => {
            try {
              await apiRequest(`/v1/users/${profile.username}/follow`, {
                method: following ? 'DELETE' : 'POST',
              });
              setFollowing(!following);
            } catch (error) {
              setErrorMessage(error instanceof Error ? error.message : 'Could not follow profile.');
            }
          }}
        />
      </View>
      <View style={styles.trips}>
        <Text style={styles.section}>PUBLISHED TRIPS</Text>
        {trips.length ? (
          trips.map((trip) => (
            <TripDossier
              key={trip.id}
              trip={trip}
              onPress={() =>
                router.push({
                  pathname: '/trip/[id]',
                  params: { id: trip.id, slug: trip.slug ?? trip.id },
                })
              }
            />
          ))
        ) : (
          <Text style={styles.bio}>No shared trips yet.</Text>
        )}
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 24 },
  profile: { paddingHorizontal: 20, alignItems: 'center', gap: 7 },
  avatarPlaceholder: {
    width: 100,
    height: 100,
    borderRadius: 50,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
    marginBottom: 6,
  },
  avatarLetter: { color: '#B7654D', fontFamily: 'Georgia', fontSize: 36 },
  name: { color: '#243129', fontFamily: 'Georgia', fontSize: 30 },
  handle: { color: '#B7654D', fontSize: 12 },
  bio: { color: '#6F766D', fontSize: 14, textAlign: 'center', maxWidth: 280, lineHeight: 20 },
  trips: { paddingHorizontal: 20, gap: 14 },
  section: { color: '#6F766D', fontSize: 10, fontWeight: '700', letterSpacing: 1.4 },
  error: { color: '#A6554D', fontSize: 12, paddingHorizontal: 20 },
});
