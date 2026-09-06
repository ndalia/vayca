import { Image } from 'expo-image';
import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useState } from 'react';
import { Share, StyleSheet, Text, View } from 'react-native';
import { Button } from '../../components/Button';
import { Screen } from '../../components/Screen';
import { TripMapPreview } from '../../components/TripMapPreview';
import { Wordmark } from '../../components/Wordmark';
import { apiRequest } from '../../lib/api';
import { formatDateRange, dayCount } from '../../lib/format';
import type { PublicTrip, TripDraft } from '@vayca/domain';

export default function TripViewerScreen() {
  const { id, slug } = useLocalSearchParams<{ id: string; slug?: string }>();
  const [trip, setTrip] = useState<TripDraft | PublicTrip | null>(null);
  const [authorName, setAuthorName] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  useEffect(() => {
    if (!id) {
      setMessage('This trip could not be found.');
      return;
    }
    const path = slug ? `/v1/public/trips/${slug}` : `/v1/trips/${id}`;
    let active = true;
    setTrip(null);
    setAuthorName(null);
    setMessage(null);
    apiRequest<{ trip: TripDraft | PublicTrip; author?: { displayName?: string } }>(path)
      .then(({ trip: result, author }) => {
        if (!active) return;
        setTrip(result);
        setAuthorName(author?.displayName ?? null);
      })
      .catch(
        (error) =>
          active &&
          setMessage(error instanceof Error ? error.message : 'This trip could not be loaded.'),
      );
    return () => {
      active = false;
    };
  }, [id, slug]);

  if (!trip)
    return (
      <Screen contentStyle={styles.content}>
        <Wordmark back />
        <View style={styles.heading}>
          <Text style={styles.title}>Loading your trip.</Text>
          {message ? <Text style={styles.summary}>{message}</Text> : null}
        </View>
      </Screen>
    );

  const currentTrip = trip;
  const days = trip.days ?? [];
  const tags = trip.tags ?? [];
  const places = days.reduce((total, day) => total + (day.stops ?? []).length, 0);
  async function save() {
    try {
      await apiRequest(`/v1/trips/${currentTrip.id}/save`, { method: 'POST' });
    } catch {
      /* signed-out preview */
    }
    setSaved(true);
    setMessage('Saved to your trips.');
  }
  async function clone() {
    try {
      await apiRequest(`/v1/trips/${currentTrip.id}/clone`, { method: 'POST' });
    } catch {
      /* signed-out preview */
    }
    setMessage('A private copy is ready in Trips.');
  }
  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      {trip.coverMediaUrl ? (
        <Image
          source={{ uri: trip.coverMediaUrl }}
          style={styles.cover}
          contentFit="cover"
          transition={250}
          accessibilityLabel={`${trip.city} cover`}
        />
      ) : (
        <View style={styles.coverPlaceholder}>
          <Text style={styles.coverMark}>✦</Text>
          <Text style={styles.coverText}>A shared trip map from VAYCA</Text>
        </View>
      )}
      <View style={styles.heading}>
        <Text style={styles.kicker}>
          {trip.city} · {dayCount(trip.startDate, trip.endDate)} days
        </Text>
        <Text style={styles.title}>{trip.title}</Text>
        <Text style={styles.author}>A trip by {authorName ?? 'You'}</Text>
        <Text style={styles.meta}>
          {formatDateRange(trip.startDate, trip.endDate)} · {places} places
        </Text>
        <Text style={styles.summary}>{trip.summary}</Text>
        <View style={styles.tags}>
          {tags.map((tag) => (
            <Text key={tag} style={styles.tag}>
              #{tag}
            </Text>
          ))}
        </View>
      </View>
      <View style={styles.actions}>
        <Button label={saved ? 'Saved' : 'Save trip'} onPress={save} />
        <Button label="Use this trip" kind="outline" onPress={clone} />
        <Button
          label="Share or copy link"
          kind="quiet"
          onPress={() =>
            Share.share({ message: `See ${trip.title} on VAYCA: ${trip.slug ?? trip.id}` })
          }
        />
      </View>
      <View style={styles.timeline}>
        <Text style={styles.timelineLabel}>THE DAYS</Text>
        {days.map((day) => (
          <View key={day.id} style={styles.day}>
            <Text style={styles.dayNo}>DAY {String(day.dayNumber).padStart(2, '0')}</Text>
            <Text style={styles.dayTitle}>{day.title}</Text>
            {'summary' in day ? <Text style={styles.daySummary}>{day.summary}</Text> : null}
            {'mapPoints' in day ? <TripMapPreview points={day.mapPoints} /> : null}
            {(day.stops ?? []).map((stop) => (
              <View key={stop.id} style={styles.stop}>
                <Text style={styles.time}>{stop.approximateStartTime ?? '—'}</Text>
                <View style={{ flex: 1 }}>
                  {'evidenceImageUrl' in stop && stop.evidenceImageUrl ? (
                    <Image
                      source={{ uri: stop.evidenceImageUrl }}
                      style={styles.stopImage}
                      contentFit="cover"
                      accessibilityLabel={stop.placeName ?? 'Trip photo'}
                    />
                  ) : null}
                  <Text style={styles.place}>{stop.placeName ?? 'Unknown place'}</Text>
                  <Text style={styles.kind}>{stop.placeType}</Text>
                  {'noteSuggestion' in stop && stop.noteSuggestion ? (
                    <Text style={styles.note}>“{stop.noteSuggestion}”</Text>
                  ) : null}
                </View>
              </View>
            ))}
          </View>
        ))}
      </View>
      {message ? <Text style={styles.message}>{message}</Text> : null}
      {'tenantId' in trip ? (
        <Text style={styles.identity}>
          trip_id · {trip.id}
          {`\n`}owner_user_id · {trip.ownerUserId}
          {`\n`}tenant_id · {trip.tenantId}
        </Text>
      ) : null}
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 20 },
  cover: { width: '100%', height: 280, backgroundColor: '#D9DED5' },
  coverPlaceholder: {
    width: '100%',
    height: 280,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 8,
  },
  coverMark: { color: '#B7654D', fontSize: 46 },
  coverText: { color: '#6F766D', fontSize: 12 },
  heading: { paddingHorizontal: 20, gap: 7 },
  kicker: { color: '#B7654D', fontSize: 11, letterSpacing: 1.1, textTransform: 'uppercase' },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 40, lineHeight: 42 },
  author: { color: '#243129', fontSize: 13, marginTop: 3 },
  meta: { color: '#6F766D', fontSize: 12 },
  summary: { color: '#6F766D', fontSize: 15, lineHeight: 22, marginTop: 10 },
  tags: { flexDirection: 'row', gap: 12, flexWrap: 'wrap', marginTop: 6 },
  tag: { color: '#B7654D', fontSize: 12 },
  actions: { paddingHorizontal: 20, gap: 2 },
  timeline: { gap: 18 },
  timelineLabel: {
    color: '#6F766D',
    fontSize: 10,
    letterSpacing: 1.4,
    fontWeight: '700',
    paddingHorizontal: 20,
  },
  day: {
    borderTopWidth: 1,
    borderTopColor: '#D9DED5',
    paddingHorizontal: 20,
    paddingTop: 14,
    gap: 6,
  },
  dayNo: { color: '#B9825E', fontSize: 10, fontWeight: '700', letterSpacing: 1.3 },
  dayTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 25 },
  daySummary: { color: '#6F766D', fontSize: 13, lineHeight: 18, marginBottom: 8 },
  stop: {
    borderTopWidth: 1,
    borderTopColor: '#E1E4DD',
    paddingVertical: 12,
    flexDirection: 'row',
    gap: 14,
  },
  time: { color: '#B7654D', fontSize: 11, fontWeight: '700', width: 40, paddingTop: 3 },
  stopImage: {
    width: '100%',
    height: 130,
    borderRadius: 3,
    backgroundColor: '#D9DED5',
    marginBottom: 7,
  },
  place: { color: '#243129', fontFamily: 'Georgia', fontSize: 21 },
  kind: {
    color: '#6F766D',
    fontSize: 9,
    textTransform: 'uppercase',
    letterSpacing: 1.2,
    marginTop: 3,
  },
  note: { color: '#243129', fontFamily: 'Georgia', fontSize: 14, marginTop: 7, lineHeight: 18 },
  message: { color: '#5C6E59', fontSize: 13, paddingHorizontal: 20 },
  identity: {
    color: '#9EA69C',
    fontFamily: 'monospace',
    fontSize: 9,
    lineHeight: 16,
    paddingHorizontal: 20,
  },
});
