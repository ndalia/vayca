import { router } from 'expo-router';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { StyleSheet, Text, TextInput, View } from 'react-native';
import { Screen, SectionHeading } from '../../components/Screen';
import { TripDossier } from '../../components/TripDossier';
import { Wordmark } from '../../components/Wordmark';
import { apiRequest } from '../../lib/api';
import type { PublicTrip } from '@vayca/domain';

export default function DiscoverScreen() {
  const [query, setQuery] = useState('');
  const trips = useQuery({
    queryKey: ['discover', query],
    queryFn: async () =>
      (
        await apiRequest<{ items: PublicTrip[] }>(
          `/v1/discover/trips?q=${encodeURIComponent(query)}`,
        )
      ).items ?? [],
  });
  const discoveredTrips = trips.data ?? [];
  return (
    <Screen contentStyle={styles.content}>
      <Wordmark />
      <View style={styles.intro}>
        <Text style={styles.eyebrow}>02 / DISCOVER</Text>
        <Text style={styles.title}>Find a trip{`\n`}with a point of view.</Text>
        <Text style={styles.body}>Search real places and the people who made them useful.</Text>
      </View>
      <TextInput
        value={query}
        onChangeText={setQuery}
        placeholder="Search public trips…"
        placeholderTextColor="#9EA69C"
        style={styles.search}
        accessibilityLabel="Search trips and people"
      />
      <View style={styles.trips}>
        <SectionHeading eyebrow="RECENT PUBLIC TRIPS" title="Start somewhere good" />
        {discoveredTrips.length ? (
          discoveredTrips.map((trip) => (
            <TripDossier
              key={trip.id}
              trip={trip}
              author="VAYCA traveler"
              onPress={() =>
                router.push({
                  pathname: '/trip/[id]',
                  params: { id: trip.id, slug: trip.slug ?? trip.id },
                })
              }
            />
          ))
        ) : (
          <View style={styles.empty}>
            <Text style={styles.emptyTitle}>Discover is empty for now.</Text>
            <Text style={styles.body}>
              Public trips will appear here after people choose to share them.
            </Text>
          </View>
        )}
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 20, gap: 26 },
  intro: { paddingTop: 8 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.4,
    fontWeight: '700',
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 40 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 14 },
  search: {
    minHeight: 52,
    borderBottomWidth: 1,
    borderBottomColor: '#243129',
    color: '#243129',
    fontSize: 16,
    paddingHorizontal: 0,
  },
  trips: { gap: 14 },
  empty: { borderTopWidth: 1, borderTopColor: '#D9DED5', paddingTop: 16, gap: 5 },
  emptyTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 21 },
});
