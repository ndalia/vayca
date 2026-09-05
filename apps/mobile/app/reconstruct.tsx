import { router, useLocalSearchParams } from 'expo-router';
import { useEffect, useMemo, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import { reconstructionStages, type ReconstructionJob } from '@vayca/domain';
import { Button } from '../components/Button';
import { Screen } from '../components/Screen';
import { Wordmark } from '../components/Wordmark';
import { apiRequest } from '../lib/api';
import { useWorkflowStore } from '../lib/store';

export default function ReconstructionScreen() {
  const { tripId } = useLocalSearchParams<{ tripId?: string }>();
  const candidateTrips = useWorkflowStore((state) => state.candidateTrips);
  const selectedCandidateId = useWorkflowStore((state) => state.selectedCandidateId);
  const allPhotos = useWorkflowStore((state) => state.cameraRollPhotos);
  const selectedPhotoCount = useWorkflowStore((state) => state.selectedPhotoCount);
  const candidate = candidateTrips.find((item) => item.id === selectedCandidateId);
  const photoCount = candidate?.photoCount ?? selectedPhotoCount;
  const photosForTrip = useMemo(
    () =>
      candidate
        ? allPhotos.filter((photo) => (candidate.assetIds ?? []).includes(photo.mediaAssetId))
        : [],
    [allPhotos, candidate],
  );
  const [job, setJob] = useState<ReconstructionJob | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    let interval: ReturnType<typeof setInterval> | undefined;
    if (!tripId) {
      setErrorMessage('No trip was selected. Start with a camera-roll scan.');
      return;
    }
    const id = tripId;
    const analysisIds = new Set(candidate?.representativeAssetIds ?? []);
    const inputPhotos =
      photosForTrip.length > 2000
        ? photosForTrip.filter((photo) => analysisIds.has(photo.mediaAssetId))
        : photosForTrip;
    const metadata = inputPhotos.map((photo) => ({
      id: photo.id,
      mediaAssetId: photo.mediaAssetId,
      takenAt: photo.takenAt,
      latitude: photo.latitude,
      longitude: photo.longitude,
      isScreenshot: photo.isScreenshot,
      selectedForAnalysis: analysisIds.size === 0 || analysisIds.has(photo.mediaAssetId),
    }));

    async function run() {
      try {
        const result = await apiRequest<{ job: ReconstructionJob }>(`/v1/trips/${id}/reconstruct`, {
          method: 'POST',
          headers: { 'idempotency-key': `mobile-${id}` },
          body: JSON.stringify({ inputPhotoCount: photoCount, photos: metadata }),
        });
        if (!mounted) return;
        setJob(result.job);
        interval = setInterval(async () => {
          try {
            const next = await apiRequest<{ job: ReconstructionJob }>(
              `/v1/trips/${id}/reconstruction`,
            );
            if (!mounted) return;
            setJob(next.job);
            if (next.job.status === 'review_ready') {
              clearInterval(interval);
              setTimeout(
                () =>
                  router.replace({
                    pathname: '/review',
                    params: { tripId: id },
                  }),
                350,
              );
            }
          } catch (error) {
            setErrorMessage(error instanceof Error ? error.message : 'Reconstruction paused.');
          }
        }, 900);
      } catch (error) {
        setErrorMessage(error instanceof Error ? error.message : 'Could not start reconstruction.');
      }
    }
    void run();
    return () => {
      mounted = false;
      if (interval) clearInterval(interval);
    };
  }, [candidate, photoCount, photosForTrip, tripId]);

  const step = job?.completedUnits ?? 0;
  const stage =
    job?.stage ??
    reconstructionStages[Math.min(step, reconstructionStages.length - 1)]?.id ??
    'identifying_places';
  const stageIndex = Math.max(
    0,
    reconstructionStages.findIndex((item) => item.id === stage),
  );
  const isReady = job?.status === 'review_ready';
  const id = tripId ?? 'not-available';

  return (
    <Screen contentStyle={styles.content}>
      <Wordmark back />
      <View style={styles.heading}>
        <Text style={styles.eyebrow}>RECONSTRUCTION</Text>
        <Text style={styles.title}>Let the photos{`\n`}tell us where you were.</Text>
        <Text style={styles.body}>
          {`We found ${photoCount} photos and are using metadata first. Only grouped evidence is analyzed; originals stay on this phone.`}
        </Text>
      </View>
      <View style={styles.summary}>
        <Text style={styles.summaryNumber}>{photoCount}</Text>
        <View>
          <Text style={styles.summaryLabel}>CAMERA-ROLL PHOTOS</Text>
          <Text style={styles.summaryBody}>
            {candidate?.representativeAssetIds?.length ?? 0} representative photos ·{' '}
            {photosForTrip.filter((photo) => photo.latitude !== null).length} GPS locations
          </Text>
        </View>
      </View>
      <View style={styles.progress}>
        <View style={styles.progressHeader}>
          <Text style={styles.progressTitle}>
            {isReady ? 'Draft ready to review' : 'Building your trip'}
          </Text>
          <Text style={styles.progressCount}>{Math.min(step, 5)} / 5</Text>
        </View>
        {reconstructionStages.slice(0, 6).map((item, index) => (
          <View key={item.id} style={styles.stage}>
            <View
              style={[
                styles.dot,
                index <= stageIndex && styles.dotOn,
                index === stageIndex && styles.dotCurrent,
              ]}
            />
            <Text style={[styles.stageText, index === stageIndex && styles.stageCurrent]}>
              {item.label}
            </Text>
            {index === stageIndex ? <Text style={styles.now}>NOW</Text> : null}
          </View>
        ))}
      </View>
      {errorMessage ? <Text style={styles.error}>{errorMessage}</Text> : null}
      {isReady ? (
        <Button
          label="Review the draft"
          onPress={() => router.replace({ pathname: '/review', params: { tripId: id } })}
        />
      ) : (
        <Button label="Keep this screen open" kind="outline" disabled />
      )}
      <Text style={styles.id}>
        {job ? `job_id · ${job.id}\n` : ''}
        {job ? `tenant_id · ${job.tenantId}\n` : ''}
        trip_id · {id}
      </Text>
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
  title: { color: '#243129', fontFamily: 'Georgia', fontSize: 39, lineHeight: 41 },
  body: { color: '#6F766D', fontSize: 14, lineHeight: 20, marginTop: 14 },
  summary: {
    marginHorizontal: 20,
    backgroundColor: '#E2E8DD',
    padding: 16,
    flexDirection: 'row',
    alignItems: 'center',
    gap: 14,
  },
  summaryNumber: { color: '#243129', fontFamily: 'Georgia', fontSize: 32 },
  summaryLabel: { color: '#5C6E59', fontSize: 10, fontWeight: '700', letterSpacing: 1.2 },
  summaryBody: { color: '#6F766D', fontSize: 12, marginTop: 5 },
  progress: {
    borderTopWidth: 1,
    borderBottomWidth: 1,
    borderColor: '#D9DED5',
    paddingVertical: 16,
    paddingHorizontal: 20,
    gap: 13,
  },
  progressHeader: { flexDirection: 'row', justifyContent: 'space-between', marginBottom: 4 },
  progressTitle: { color: '#243129', fontFamily: 'Georgia', fontSize: 20 },
  progressCount: { color: '#B9825E', fontSize: 12, fontWeight: '700' },
  stage: { flexDirection: 'row', alignItems: 'center', minHeight: 27, gap: 12 },
  dot: { width: 8, height: 8, borderRadius: 4, borderWidth: 1, borderColor: '#9EA69C' },
  dotOn: { backgroundColor: '#B9825E', borderColor: '#B9825E' },
  dotCurrent: {
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: '#B7654D',
    borderColor: '#B7654D',
  },
  stageText: { color: '#9EA69C', fontSize: 13, flex: 1 },
  stageCurrent: { color: '#243129', fontWeight: '700' },
  now: { color: '#B7654D', fontSize: 9, letterSpacing: 1, fontWeight: '700' },
  error: { color: '#A6554D', fontSize: 12, lineHeight: 18, paddingHorizontal: 20 },
  id: { color: '#9EA69C', fontFamily: 'monospace', fontSize: 10, textAlign: 'center' },
});
