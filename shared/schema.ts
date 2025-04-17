import { pgTable, text, serial, integer, boolean, timestamp, jsonb, foreignKey, unique } from "drizzle-orm/pg-core";
import { createInsertSchema } from "drizzle-zod";
import { z } from "zod";
import { relations } from "drizzle-orm";

export const users = pgTable("users", {
  id: serial("id").primaryKey(),
  username: text("username").notNull().unique(),
  password: text("password").notNull(),
  name: text("name").notNull(),
  email: text("email").notNull(),
  bio: text("bio"),
  location: text("location"),
  profileImage: text("profile_image"),
  createdAt: timestamp("created_at").defaultNow(),
});

export const preferences = pgTable("preferences", {
  id: serial("id").primaryKey(),
  userId: integer("user_id").notNull().references(() => users.id, { onDelete: 'cascade' }),
  categories: text("categories").array().notNull(),
});

export const destinations = pgTable("destinations", {
  id: serial("id").primaryKey(),
  name: text("name").notNull(),
  country: text("country").notNull(),
  description: text("description"),
  imageUrl: text("image_url"),
  itineraryCount: integer("itinerary_count").default(0),
});

export const itineraries = pgTable("itineraries", {
  id: serial("id").primaryKey(),
  userId: integer("user_id").notNull().references(() => users.id, { onDelete: 'cascade' }),
  title: text("title").notNull(),
  destination: text("destination").notNull(),
  duration: text("duration").notNull(),
  description: text("description"),
  coverImage: text("cover_image"),
  rating: integer("rating"),
  viewCount: integer("view_count").default(0),
  tags: text("tags").array(),
  createdAt: timestamp("created_at").defaultNow(),
});

export const days = pgTable("days", {
  id: serial("id").primaryKey(),
  itineraryId: integer("itinerary_id").notNull().references(() => itineraries.id, { onDelete: 'cascade' }),
  dayNumber: integer("day_number").notNull(),
  title: text("title").notNull(),
});

export const activities = pgTable("activities", {
  id: serial("id").primaryKey(),
  dayId: integer("day_id").notNull().references(() => days.id, { onDelete: 'cascade' }),
  title: text("title").notNull(),
  time: text("time"),
  description: text("description"),
  order: integer("order").notNull(),
});

export const bookmarks = pgTable("bookmarks", {
  id: serial("id").primaryKey(),
  userId: integer("user_id").notNull().references(() => users.id, { onDelete: 'cascade' }),
  itineraryId: integer("itinerary_id").notNull().references(() => itineraries.id, { onDelete: 'cascade' }),
}, (table) => {
  return {
    uniq: unique().on(table.userId, table.itineraryId),
  };
});

export const follows = pgTable("follows", {
  id: serial("id").primaryKey(),
  followerId: integer("follower_id").notNull().references(() => users.id, { onDelete: 'cascade' }),
  followingId: integer("following_id").notNull().references(() => users.id, { onDelete: 'cascade' }),
}, (table) => {
  return {
    uniq: unique().on(table.followerId, table.followingId),
  };
});

// Insert schemas
export const insertUserSchema = createInsertSchema(users).omit({ id: true, createdAt: true });
export const insertPreferenceSchema = createInsertSchema(preferences).omit({ id: true });
export const insertDestinationSchema = createInsertSchema(destinations).omit({ id: true, itineraryCount: true });
export const insertItinerarySchema = createInsertSchema(itineraries).omit({ 
  id: true, 
  createdAt: true, 
  viewCount: true, 
  rating: true 
});
export const insertDaySchema = createInsertSchema(days).omit({ id: true });
export const insertActivitySchema = createInsertSchema(activities).omit({ id: true });
export const insertBookmarkSchema = createInsertSchema(bookmarks).omit({ id: true });
export const insertFollowSchema = createInsertSchema(follows).omit({ id: true });

// Relations
export const usersRelations = relations(users, ({ many, one }) => ({
  preferences: one(preferences, { fields: [users.id], references: [preferences.userId] }),
  itineraries: many(itineraries),
  bookmarks: many(bookmarks),
  followedBy: many(follows, { relationName: "following" }),
  following: many(follows, { relationName: "follower" }),
}));

export const preferencesRelations = relations(preferences, ({ one }) => ({
  user: one(users, { fields: [preferences.userId], references: [users.id] }),
}));

export const itinerariesRelations = relations(itineraries, ({ one, many }) => ({
  user: one(users, { fields: [itineraries.userId], references: [users.id] }),
  days: many(days),
  bookmarks: many(bookmarks),
}));

export const daysRelations = relations(days, ({ one, many }) => ({
  itinerary: one(itineraries, { fields: [days.itineraryId], references: [itineraries.id] }),
  activities: many(activities),
}));

export const activitiesRelations = relations(activities, ({ one }) => ({
  day: one(days, { fields: [activities.dayId], references: [days.id] }),
}));

export const bookmarksRelations = relations(bookmarks, ({ one }) => ({
  user: one(users, { fields: [bookmarks.userId], references: [users.id] }),
  itinerary: one(itineraries, { fields: [bookmarks.itineraryId], references: [itineraries.id] }),
}));

export const followsRelations = relations(follows, ({ one }) => ({
  follower: one(users, { fields: [follows.followerId], references: [users.id], relationName: "follower" }),
  following: one(users, { fields: [follows.followingId], references: [users.id], relationName: "following" }),
}));

// Types
export type User = typeof users.$inferSelect;
export type InsertUser = z.infer<typeof insertUserSchema>;

export type Preference = typeof preferences.$inferSelect;
export type InsertPreference = z.infer<typeof insertPreferenceSchema>;

export type Destination = typeof destinations.$inferSelect;
export type InsertDestination = z.infer<typeof insertDestinationSchema>;

export type Itinerary = typeof itineraries.$inferSelect;
export type InsertItinerary = z.infer<typeof insertItinerarySchema>;

export type Day = typeof days.$inferSelect;
export type InsertDay = z.infer<typeof insertDaySchema>;

export type Activity = typeof activities.$inferSelect;
export type InsertActivity = z.infer<typeof insertActivitySchema>;

export type Bookmark = typeof bookmarks.$inferSelect;
export type InsertBookmark = z.infer<typeof insertBookmarkSchema>;

export type Follow = typeof follows.$inferSelect;
export type InsertFollow = z.infer<typeof insertFollowSchema>;
