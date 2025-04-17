import { 
  users, User, InsertUser,
  preferences, Preference, InsertPreference,
  destinations, Destination, InsertDestination,
  itineraries, Itinerary, InsertItinerary,
  days, Day, InsertDay,
  activities, Activity, InsertActivity,
  bookmarks, Bookmark, InsertBookmark,
  follows, Follow, InsertFollow,
} from "@shared/schema";

import { db } from "./db";
import { eq, and, desc } from "drizzle-orm";
import { IStorage } from "./storage";

export class DatabaseStorage implements IStorage {
  async getUser(id: number): Promise<User | undefined> {
    const [user] = await db.select().from(users).where(eq(users.id, id));
    return user || undefined;
  }

  async getUserByUsername(username: string): Promise<User | undefined> {
    const [user] = await db.select().from(users).where(eq(users.username, username));
    return user || undefined;
  }

  async createUser(insertUser: InsertUser): Promise<User> {
    const [user] = await db
      .insert(users)
      .values(insertUser)
      .returning();
    return user;
  }
  
  async getPreferencesByUserId(userId: number): Promise<Preference | undefined> {
    const [preference] = await db.select().from(preferences).where(eq(preferences.userId, userId));
    return preference || undefined;
  }
  
  async createPreference(preference: InsertPreference): Promise<Preference> {
    const [newPreference] = await db.insert(preferences).values(preference).returning();
    return newPreference;
  }
  
  async updatePreference(preference: Preference): Promise<Preference> {
    const [updatedPreference] = await db
      .update(preferences)
      .set(preference)
      .where(eq(preferences.id, preference.id))
      .returning();
    return updatedPreference;
  }
  
  async getDestinations(): Promise<Destination[]> {
    return await db.select().from(destinations);
  }
  
  async getDestination(id: number): Promise<Destination | undefined> {
    const [destination] = await db.select().from(destinations).where(eq(destinations.id, id));
    return destination || undefined;
  }
  
  async createDestination(destination: InsertDestination): Promise<Destination> {
    const [newDestination] = await db.insert(destinations).values(destination).returning();
    return newDestination;
  }
  
  async getItineraries(): Promise<Itinerary[]> {
    return await db.select().from(itineraries).orderBy(desc(itineraries.createdAt));
  }
  
  async getItinerary(id: number): Promise<Itinerary | undefined> {
    const [itinerary] = await db.select().from(itineraries).where(eq(itineraries.id, id));
    return itinerary || undefined;
  }
  
  async getItinerariesByUserId(userId: number): Promise<Itinerary[]> {
    return await db.select().from(itineraries).where(eq(itineraries.userId, userId));
  }
  
  async getRecommendedItineraries(categories: string[]): Promise<Itinerary[]> {
    // In a real application, we would implement more sophisticated recommendation logic
    return await db.select().from(itineraries).limit(10);
  }
  
  async createItinerary(itinerary: InsertItinerary): Promise<Itinerary> {
    const [newItinerary] = await db.insert(itineraries).values(itinerary).returning();
    return newItinerary;
  }
  
  async updateItineraryViewCount(id: number): Promise<Itinerary | undefined> {
    const [itinerary] = await db.select().from(itineraries).where(eq(itineraries.id, id));
    if (!itinerary) return undefined;
    
    const viewCount = itinerary.viewCount !== null ? itinerary.viewCount + 1 : 1;
    const [updatedItinerary] = await db
      .update(itineraries)
      .set({ viewCount })
      .where(eq(itineraries.id, id))
      .returning();
    
    return updatedItinerary;
  }
  
  async getDaysByItineraryId(itineraryId: number): Promise<Day[]> {
    return await db.select().from(days).where(eq(days.itineraryId, itineraryId));
  }
  
  async createDay(day: InsertDay): Promise<Day> {
    const [newDay] = await db.insert(days).values(day).returning();
    return newDay;
  }
  
  async getActivitiesByDayId(dayId: number): Promise<Activity[]> {
    return await db.select().from(activities)
      .where(eq(activities.dayId, dayId))
      .orderBy(activities.order);
  }
  
  async createActivity(activity: InsertActivity): Promise<Activity> {
    const [newActivity] = await db.insert(activities).values(activity).returning();
    return newActivity;
  }
  
  async getBookmarksByUserId(userId: number): Promise<Bookmark[]> {
    return await db.select().from(bookmarks).where(eq(bookmarks.userId, userId));
  }
  
  async getBookmarkByUserAndItinerary(userId: number, itineraryId: number): Promise<Bookmark | undefined> {
    const [bookmark] = await db.select().from(bookmarks)
      .where(and(
        eq(bookmarks.userId, userId),
        eq(bookmarks.itineraryId, itineraryId)
      ));
    return bookmark || undefined;
  }
  
  async createBookmark(bookmark: InsertBookmark): Promise<Bookmark> {
    const [newBookmark] = await db.insert(bookmarks).values(bookmark).returning();
    return newBookmark;
  }
  
  async deleteBookmark(id: number): Promise<boolean> {
    const result = await db.delete(bookmarks).where(eq(bookmarks.id, id));
    return result.rowCount ? result.rowCount > 0 : false;
  }
  
  async getFollowersByUserId(userId: number): Promise<User[]> {
    const followers = await db.select({
      user: users
    })
    .from(follows)
    .innerJoin(users, eq(follows.followerId, users.id))
    .where(eq(follows.followingId, userId));
    
    return followers.map(f => f.user);
  }
  
  async getFollowingByUserId(userId: number): Promise<User[]> {
    const following = await db.select({
      user: users
    })
    .from(follows)
    .innerJoin(users, eq(follows.followingId, users.id))
    .where(eq(follows.followerId, userId));
    
    return following.map(f => f.user);
  }
  
  async getFollowByUserIds(followerId: number, followingId: number): Promise<Follow | undefined> {
    const [follow] = await db.select().from(follows)
      .where(and(
        eq(follows.followerId, followerId),
        eq(follows.followingId, followingId)
      ));
    return follow || undefined;
  }
  
  async createFollow(follow: InsertFollow): Promise<Follow> {
    const [newFollow] = await db.insert(follows).values(follow).returning();
    return newFollow;
  }
  
  async deleteFollow(id: number): Promise<boolean> {
    const result = await db.delete(follows).where(eq(follows.id, id));
    return result.rowCount ? result.rowCount > 0 : false;
  }
}