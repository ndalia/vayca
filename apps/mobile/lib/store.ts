import { create } from 'zustand';
import type { CandidateTrip, PhotoEvidence } from '@vayca/domain';
import type { AccountIdentity } from './api';

interface WorkflowState {
  sessionRevision: number;
  account: AccountIdentity | null;
  cameraRollPhotos: PhotoEvidence[];
  candidateTrips: CandidateTrip[];
  selectedCandidateId: string | null;
  selectedPhotoCount: number;
  selectedPhotoAssetIds: string[];
  coverMediaAssetId: string | null;
  setAccount: (account: AccountIdentity | null) => void;
  setCameraRoll: (
    photos: PhotoEvidence[],
    candidates: CandidateTrip[],
    sessionRevision: number,
  ) => boolean;
  setCandidateTripId: (candidateId: string, tripId: string) => void;
  reorderCandidates: (candidateIds: string[]) => void;
  setCandidate: (candidateId: string) => void;
  setPhotoCount: (count: number) => void;
  setSelectedPhotoAssetIds: (assetIds: string[]) => void;
  togglePhoto: (assetId: string) => void;
  setCoverMediaAssetId: (assetId: string | null) => void;
  reset: () => void;
}

export const useWorkflowStore = create<WorkflowState>((set) => ({
  sessionRevision: 0,
  account: null,
  cameraRollPhotos: [],
  candidateTrips: [],
  selectedCandidateId: null,
  selectedPhotoCount: 0,
  selectedPhotoAssetIds: [],
  coverMediaAssetId: null,
  setAccount: (account) => set({ account }),
  setCameraRoll: (cameraRollPhotos, candidateTrips, sessionRevision) => {
    let accepted = false;
    set((state) => {
      if (state.sessionRevision !== sessionRevision) return state;
      accepted = true;
      return {
        cameraRollPhotos,
        candidateTrips,
        selectedPhotoCount: cameraRollPhotos.length,
        selectedCandidateId: candidateTrips[0]?.id ?? null,
        selectedPhotoAssetIds: [],
        coverMediaAssetId: null,
      };
    });
    return accepted;
  },
  setCandidateTripId: (candidateId, tripId) =>
    set((state) => ({
      candidateTrips: state.candidateTrips.map((candidate) =>
        candidate.id === candidateId ? { ...candidate, tripId } : candidate,
      ),
    })),
  reorderCandidates: (candidateIds) =>
    set((state) => {
      const order = new Map(candidateIds.map((candidateId, index) => [candidateId, index]));
      return {
        candidateTrips: [...state.candidateTrips].sort(
          (first, second) =>
            (order.get(first.id) ?? state.candidateTrips.length) -
            (order.get(second.id) ?? state.candidateTrips.length),
        ),
      };
    }),
  setCandidate: (selectedCandidateId) =>
    set((state) => {
      const candidate = state.candidateTrips.find((item) => item.id === selectedCandidateId);
      const selectedPhotoAssetIds = candidate?.representativeAssetIds?.slice(0, 4) ?? [];
      return {
        selectedCandidateId,
        selectedPhotoCount: candidate?.photoCount ?? state.selectedPhotoCount,
        selectedPhotoAssetIds,
        coverMediaAssetId: selectedPhotoAssetIds[0] ?? null,
      };
    }),
  setPhotoCount: (selectedPhotoCount) => set({ selectedPhotoCount }),
  setSelectedPhotoAssetIds: (selectedPhotoAssetIds) => set({ selectedPhotoAssetIds }),
  togglePhoto: (assetId) =>
    set((state) => {
      const removing = state.selectedPhotoAssetIds.includes(assetId);
      return {
        selectedPhotoAssetIds: removing
          ? state.selectedPhotoAssetIds.filter((id) => id !== assetId)
          : [...state.selectedPhotoAssetIds, assetId].slice(0, 12),
        coverMediaAssetId:
          removing && state.coverMediaAssetId === assetId ? null : state.coverMediaAssetId,
      };
    }),
  setCoverMediaAssetId: (coverMediaAssetId) => set({ coverMediaAssetId }),
  reset: () =>
    set((state) => ({
      sessionRevision: state.sessionRevision + 1,
      account: null,
      cameraRollPhotos: [],
      candidateTrips: [],
      selectedCandidateId: null,
      selectedPhotoCount: 0,
      selectedPhotoAssetIds: [],
      coverMediaAssetId: null,
    })),
}));
