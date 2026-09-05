import { router } from 'expo-router';
import { useQuery } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import { Screen, SectionHeading } from '../../components/Screen';
import { TripDossier } from '../../components/TripDossier';
import { Wordmark } from '../../components/Wordmark';
import { apiRequest } from '../../lib/api';
import type { TripDraft } from '@vayca/domain';

const filters = ['Drafts', 'Processing', 'Published', 'Saved'] as const;

export default function TripsScreen() {
  const [filter, setFilter] = useState<(typeof filters)[number]>('Drafts');
  const query = useQuery({
    queryKey: ['trips'],
    queryFn: async () => (await apiRequest<{ items: TripDraft[] }>('/v1/trips')).items ?? [],
  });
  const allTrips = Array.isArray(query.data) ? query.data : [];
  const shown = useMemo(
    () =>
      allTrips.filter((trip) =>
        filter === 'Drafts'
          ? trip.status === 'draft'
          : filter === 'Processing'
            ? trip.status === 'processing'
            : filter === 'Published'
              ? trip.status === 'published'
              : trip.id === 'trip-alex-amalfi',
      ),
    [allTrips, filter],
  );
  return (
    <Screen contentStyle={styles.content}>
      <Wordmark />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>03 / YOUR LIBRARY</Text>
        <Text style={styles.title}>Trips you’ve{`\n`}actually taken.</Text>
        <Text style={styles.body}>Drafts stay private. Every published trip starts here.</Text>
      </View>
      <View style={styles.filters}>
        {filters.map((item) => (
          <Pressable
            key={item}
            onPress={() => setFilter(item)}
            style={[styles.filter, filter === item && styles.filterActive]}
            accessibilityRole="tab"
            accessibilityState={{ selected: filter === item }}
          >
            <Text style={[styles.filterText, filter === item && styles.filterTextActive]}>
              {item}
            </Text>
          </Pressable>
        ))}
      </View>
      <View style={styles.list}>
        {shown.length ? (
          shown.map((trip) => (
            <View key={trip.id}>
              <View style={styles.stateLine}>
                <Text style={styles.state}>
                  {trip.status === 'processing'
                    ? 'PROCESSING'
                    : trip.status === 'published'
                      ? 'PUBLISHED'
                      : 'DRAFT'}
                </Text>
                <Text style={styles.id}>trip_id · {trip.id}</Text>
              </View>
              <TripDossier
                trip={trip}
                onPress={() =>
                  trip.status === 'published'
                    ? router.push({ pathname: '/trip/[id]', params: { id: trip.id } })
                    : trip.status === 'processing'
                      ? router.push({ pathname: '/reconstruct', params: { tripId: trip.id } })
                      : router.push({ pathname: '/review', params: { tripId: trip.id } })
                }
              />
            </View>
          ))
        ) : (
          <View style={styles.empty}>
            <Text style={styles.emptyTitle}>Nothing here yet.</Text>
            <Text style={styles.body}>
              Choose photos from Home and your first draft will appear in this shelf.
            </Text>
          </View>
        )}
      </View>
      <Pressable onPress={() => router.push('/import')} style={styles.add}>
        <Text style={styles.addText}>+ Build a trip from photos</Text>
      </Pressable>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 20, gap: 24 },
  heading: { paddingTop: 8 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    letterSpacing: 1.4,
    fontWeight: '700',
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 40 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 12 },
  filters: { flexDirection: 'row', borderBottomWidth: 1, borderBottomColor: '#D9DED5' },
  filter: {
    minHeight: 44,
    justifyContent: 'center',
    marginRight: 18,
    borderBottomWidth: 2,
    borderBottomColor: 'transparent',
  },
  filterActive: { borderBottomColor: '#B7654D' },
  filterText: { color: '#6F766D', fontSize: 12 },
  filterTextActive: { color: '#243129', fontWeight: '700' },
  list: { gap: 24 },
  stateLine: { flexDirection: 'row', justifyContent: 'space-between', marginBottom: -12 },
  state: { color: '#6F766D', fontSize: 10, letterSpacing: 1.2, fontWeight: '700' },
  id: { color: '#9EA69C', fontSize: 9, fontFamily: 'monospace' },
  empty: { borderTopWidth: 1, borderTopColor: '#D9DED5', paddingTop: 16 },
  emptyTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 22 },
  add: { borderTopWidth: 1, borderTopColor: '#D9DED5', paddingTop: 16 },
  addText: { color: '#B7654D', fontSize: 14, fontWeight: '700' },
});
