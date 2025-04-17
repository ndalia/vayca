import { 
  User, InsertUser,
  Preference, InsertPreference,
  Destination, InsertDestination,
  Itinerary, InsertItinerary,
  Day, InsertDay,
  Activity, InsertActivity,
  Bookmark, InsertBookmark,
  Follow, InsertFollow
} from "@shared/schema";

export interface IStorage {
  // Users
  getUser(id: number): Promise<User | undefined>;
  getUserByUsername(username: string): Promise<User | undefined>;
  createUser(user: InsertUser): Promise<User>;
  
  // Preferences
  getPreferencesByUserId(userId: number): Promise<Preference | undefined>;
  createPreference(preference: InsertPreference): Promise<Preference>;
  updatePreference(preference: Preference): Promise<Preference>;
  
  // Destinations
  getDestinations(): Promise<Destination[]>;
  getDestination(id: number): Promise<Destination | undefined>;
  createDestination(destination: InsertDestination): Promise<Destination>;
  
  // Itineraries
  getItineraries(): Promise<Itinerary[]>;
  getItinerary(id: number): Promise<Itinerary | undefined>;
  getItinerariesByUserId(userId: number): Promise<Itinerary[]>;
  getRecommendedItineraries(categories: string[]): Promise<Itinerary[]>;
  createItinerary(itinerary: InsertItinerary): Promise<Itinerary>;
  updateItineraryViewCount(id: number): Promise<Itinerary | undefined>;
  
  // Days
  getDaysByItineraryId(itineraryId: number): Promise<Day[]>;
  createDay(day: InsertDay): Promise<Day>;
  
  // Activities
  getActivitiesByDayId(dayId: number): Promise<Activity[]>;
  createActivity(activity: InsertActivity): Promise<Activity>;
  
  // Bookmarks
  getBookmarksByUserId(userId: number): Promise<Bookmark[]>;
  getBookmarkByUserAndItinerary(userId: number, itineraryId: number): Promise<Bookmark | undefined>;
  createBookmark(bookmark: InsertBookmark): Promise<Bookmark>;
  deleteBookmark(id: number): Promise<boolean>;
  
  // Follows
  getFollowersByUserId(userId: number): Promise<User[]>;
  getFollowingByUserId(userId: number): Promise<User[]>;
  getFollowByUserIds(followerId: number, followingId: number): Promise<Follow | undefined>;
  createFollow(follow: InsertFollow): Promise<Follow>;
  deleteFollow(id: number): Promise<boolean>;
}

import { DatabaseStorage } from "./database-storage";
export const storage = new DatabaseStorage();