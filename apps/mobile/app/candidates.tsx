import { Image } from 'expo-image';
import { router } from 'expo-router';
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import type { CandidateTrip } from '@vayca/domain';
import { Button } from '../components/Button';
import { Screen } from '../components/Screen';
import { TripMapPreview } from '../components/TripMapPreview';
import { Wordmark } from '../components/Wordmark';
import { apiRequest, getCurrentUser } from '../lib/api';
import { saveImportManifest } from '../lib/import-state';
import { dayCount, formatDateRange } from '../lib/format';
import { useWorkflowStore } from '../lib/store';

export default function CandidatesScreen() {
  const account = useWorkflowStore((state) => state.account);
  const storedCandidates = useWorkflowStore((state) => state.candidateTrips);
  const candidates: CandidateTrip[] = storedCandidates;
  const [selected, setSelected] = useState(candidates[0]?.id ?? '');
  const [busy, setBusy] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const setCandidate = useWorkflowStore((state) => state.setCandidate);
  const setCandidateTripId = useWorkflowStore((state) => state.setCandidateTripId);
  const reorderCandidates = useWorkflowStore((state) => state.reorderCandidates);
  const setPhotoCount = useWorkflowStore((state) => state.setPhotoCount);

  useEffect(() => {
    if (!candidates.some((candidate) => candidate.id === selected))
      setSelected(candidates[0]?.id ?? '');
  }, [candidates, selected]);

  function moveCandidate(candidateId: string, direction: -1 | 1) {
    const index = candidates.findIndex((candidate) => candidate.id === candidateId);
    const nextIndex = index + direction;
    if (index < 0 || nextIndex < 0 || nextIndex >= candidates.length) return;
    const ids = candidates.map((candidate) => candidate.id);
    [ids[index], ids[nextIndex]] = [ids[nextIndex]!, ids[index]!];
    reorderCandidates(ids);
  }

  async function continueToReconstruction() {
    const candidate = candidates.find((item) => item.id === selected);
    if (!candidate) return;
    setBusy(true);
    setErrorMessage(null);
    try {
      const user = account ?? (await getCurrentUser());
      let tripId = candidate.tripId;
      if (!tripId) {
        const result = await apiRequest<{ trip: { id: string } }>('/v1/trips', {
          method: 'POST',
          body: JSON.stringify({
            title:
              candidate.city === 'Location unknown' || candidate.city === 'Nearby location'
                ? 'Trip from my camera roll'
                : `Trip in ${candidate.city}`,
            city: candidate.city,
            country: candidate.country,
            timezone: candidate.timezone ?? 'UTC',
            startDate: candidate.startDate ?? '',
            endDate: candidate.endDate ?? candidate.startDate ?? '',
            summary: 'A private trip draft built from camera-roll metadata.',
          }),
        });
        tripId = result.trip.id;
        setCandidateTripId(candidate.id, tripId);
      }
      setCandidate(candidate.id);
      setPhotoCount(candidate.photoCount);
      await saveImportManifest({
        id: `import-${candidate.id}`,
        tenantId: user.tenantId,
        ownerUserId: user.id,
        tripId,
        status: 'candidate_confirmed',
        expectedAssetCount: candidate.photoCount,
        uploadedAssetCount: 0,
        updatedAt: new Date().toISOString(),
      });
      router.push({ pathname: '/reconstruct', params: { tripId } });
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : 'Could not create this trip.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>LIKELY PAST TRIPS</Text>
        <Text style={styles.title}>What should{`\n`}we reconstruct first?</Text>
        <Text style={styles.body}>
          VAYCA grouped photos into areas instead of raw coordinates. Choose a card to start, or use
          the arrows to set the order for the rest of your trips.
        </Text>
      </View>
      {!candidates.length ? (
        <View style={styles.empty}>
          <Text style={styles.emptyTitle}>No likely trips yet.</Text>
          <Text style={styles.body}>
            Choose a smaller set of photos from one trip and try again.
          </Text>
          <Button
            label="Choose photos"
            kind="outline"
            onPress={() => router.replace('/import?manual=1')}
          />
        </View>
      ) : null}
      <View style={styles.list}>
        {candidates.map((candidate, index) => {
          const preview = candidate.previewUris?.[0];
          return (
            <Pressable
              key={candidate.id}
              onPress={() => setSelected(candidate.id)}
              style={[styles.candidate, selected === candidate.id && styles.selected]}
              accessibilityRole="radio"
              accessibilityState={{ checked: selected === candidate.id }}
            >
              {preview ? (
                <Image
                  source={{ uri: preview }}
                  style={styles.image}
                  contentFit="cover"
                  accessibilityLabel={`${candidate.city} preview`}
                />
              ) : (
                <View style={styles.imagePlaceholder} accessibilityLabel="Trip icon">
                  <Text style={styles.imageMark}>✦</Text>
                </View>
              )}
              <View style={styles.info}>
                <Text style={styles.city}>{candidate.city}</Text>
                <Text style={styles.country}>{candidate.country}</Text>
                <Text style={styles.date}>
                  {candidate.startDate && candidate.endDate
                    ? formatDateRange(candidate.startDate, candidate.endDate)
                    : 'Dates to confirm'}
                </Text>
                <Text style={styles.meta}>
                  {candidate.dayCount ??
                    (candidate.startDate && candidate.endDate
                      ? dayCount(candidate.startDate, candidate.endDate)
                      : 1)}{' '}
                  days · {candidate.photoCount} photos
                </Text>
                <Text style={styles.locationMeta}>
                  {candidate.gpsPhotoCount
                    ? `${candidate.gpsPhotoCount} of ${candidate.photoCount} photos have GPS`
                    : 'No GPS points'}
                </Text>
              </View>
              <View style={styles.orderControls}>
                <Text style={styles.orderLabel}>{`TRIP ${index + 1} OF ${candidates.length}`}</Text>
                <View style={styles.orderButtons}>
                  <Pressable
                    onPress={() => moveCandidate(candidate.id, -1)}
                    disabled={index === 0}
                    style={[styles.orderButton, index === 0 && styles.orderButtonDisabled]}
                    accessibilityRole="button"
                    accessibilityLabel="Move trip earlier"
                    accessibilityHint="Moves this trip up in the processing order"
                  >
                    <Text style={styles.orderButtonText}>↑</Text>
                  </Pressable>
                  <Pressable
                    onPress={() => moveCandidate(candidate.id, 1)}
                    disabled={index === candidates.length - 1}
                    style={[
                      styles.orderButton,
                      index === candidates.length - 1 && styles.orderButtonDisabled,
                    ]}
                    accessibilityRole="button"
                    accessibilityLabel="Move trip later"
                    accessibilityHint="Moves this trip down in the processing order"
                  >
                    <Text style={styles.orderButtonText}>↓</Text>
                  </Pressable>
                </View>
              </View>
              <View style={[styles.radio, selected === candidate.id && styles.radioOn]} />
              {selected === candidate.id ? (
                <View style={styles.mapWrap}>
                  <TripMapPreview points={candidate.mapPoints} compact />
                </View>
              ) : null}
            </Pressable>
          );
        })}
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      <View style={styles.footer}>
        <Button
          label={
            candidates.length > 1
              ? `Start trip ${Math.max(candidates.findIndex((candidate) => candidate.id === selected) + 1, 1)} of ${candidates.length}`
              : 'Use this trip'
          }
          onPress={continueToReconstruction}
          loading={busy}
          disabled={!selected}
        />
        <Text style={styles.footerNote}>
          We use metadata first and keep originals on this phone. You will choose the photos that
          can be attached later.
        </Text>
      </View>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { paddingHorizontal: 0, gap: 26 },
  heading: { paddingHorizontal: 20, paddingTop: 16 },
  eyebrow: {
    color: '#B7654D',
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 1.5,
    marginBottom: 12,
  },
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 38, lineHeight: 40 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 14 },
  empty: { marginHorizontal: 20, gap: 10, padding: 18, backgroundColor: '#E8DED0' },
  emptyTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 22 },
  list: { gap: 12, paddingHorizontal: 20 },
  candidate: {
    borderWidth: 1,
    borderColor: '#D9DED5',
    borderRadius: 6,
    padding: 12,
    flexDirection: 'row',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 12,
  },
  selected: { borderColor: '#B7654D', backgroundColor: '#FCFAF3' },
  image: { width: 70, height: 70, borderRadius: 4, backgroundColor: '#D9DED5' },
  imagePlaceholder: {
    width: 70,
    height: 70,
    borderRadius: 4,
    backgroundColor: '#E0E8DE',
    alignItems: 'center',
    justifyContent: 'center',
  },
  imageMark: { color: '#B7654D', fontSize: 28 },
  info: { flex: 1, minWidth: 150 },
  city: { color: '#243129', fontFamily: 'Georgia', fontSize: 20 },
  country: { color: '#6F766D', fontSize: 11, marginTop: 2 },
  date: { color: '#6F766D', fontSize: 12, marginTop: 6 },
  meta: { color: '#B7654D', fontSize: 12, marginTop: 5 },
  locationMeta: { color: '#9EA69C', fontSize: 10, marginTop: 3 },
  orderControls: { alignItems: 'flex-end', gap: 6 },
  orderLabel: { color: '#9EA69C', fontSize: 9, fontWeight: '700', letterSpacing: 0.8 },
  orderButtons: { flexDirection: 'row', gap: 4 },
  orderButton: {
    width: 28,
    height: 28,
    borderWidth: 1,
    borderColor: '#C8D0C5',
    borderRadius: 14,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#FCFAF3',
  },
  orderButtonDisabled: { opacity: 0.3 },
  orderButtonText: { color: '#243129', fontSize: 16, lineHeight: 18 },
  mapWrap: { width: '100%' },
  radio: { width: 20, height: 20, borderRadius: 10, borderWidth: 1, borderColor: '#9EA69C' },
  radioOn: { borderWidth: 6, borderColor: '#B7654D' },
  error: { color: '#A6554D', fontSize: 12, paddingHorizontal: 20 },
  footer: { paddingHorizontal: 20, gap: 12 },
  footerNote: { color: '#6F766D', fontSize: 11, lineHeight: 16, textAlign: 'center' },
});
