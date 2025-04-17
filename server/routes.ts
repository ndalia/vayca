import type { Express, Request, Response } from "express";
import { createServer, type Server } from "http";
import { storage } from "./storage";
import { 
  insertUserSchema, 
  insertPreferenceSchema, 
  insertItinerarySchema, 
  insertDaySchema, 
  insertActivitySchema, 
  insertBookmarkSchema, 
  insertFollowSchema 
} from "@shared/schema";
import { ZodError } from "zod";
import { fromZodError } from "zod-validation-error";

export async function registerRoutes(app: Express): Promise<Server> {
  const httpServer = createServer(app);

  // Error handler for validation errors
  const handleZodError = (err: unknown, res: Response) => {
    if (err instanceof ZodError) {
      const validationError = fromZodError(err);
      return res.status(400).json({ error: validationError.message });
    }
    return res.status(500).json({ error: 'An unexpected error occurred' });
  };

  // User routes
  app.post('/api/auth/register', async (req, res) => {
    try {
      const userData = insertUserSchema.parse(req.body);
      const existingUser = await storage.getUserByUsername(userData.username);
      
      if (existingUser) {
        return res.status(409).json({ error: 'Username already exists' });
      }
      
      const user = await storage.createUser(userData);
      // Don't return the password
      const { password, ...userWithoutPassword } = user;
      
      return res.status(201).json(userWithoutPassword);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  app.post('/api/auth/login', async (req, res) => {
    try {
      const { username, password } = req.body;
      
      if (!username || !password) {
        return res.status(400).json({ error: 'Username and password are required' });
      }
      
      const user = await storage.getUserByUsername(username);
      
      if (!user || user.password !== password) {
        return res.status(401).json({ error: 'Invalid credentials' });
      }
      
      // Don't return the password
      const { password: _, ...userWithoutPassword } = user;
      
      return res.status(200).json(userWithoutPassword);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/users/:id', async (req, res) => {
    try {
      const userId = parseInt(req.params.id);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const user = await storage.getUser(userId);
      
      if (!user) {
        return res.status(404).json({ error: 'User not found' });
      }
      
      // Don't return the password
      const { password, ...userWithoutPassword } = user;
      
      return res.status(200).json(userWithoutPassword);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  // Preferences routes
  app.get('/api/users/:userId/preferences', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const preferences = await storage.getPreferencesByUserId(userId);
      
      if (!preferences) {
        return res.status(404).json({ error: 'Preferences not found' });
      }
      
      return res.status(200).json(preferences);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/users/:userId/preferences', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const preferenceData = insertPreferenceSchema.parse({ ...req.body, userId });
      
      // Check if user exists
      const user = await storage.getUser(userId);
      if (!user) {
        return res.status(404).json({ error: 'User not found' });
      }
      
      // Check if user already has preferences
      const existingPreferences = await storage.getPreferencesByUserId(userId);
      
      if (existingPreferences) {
        const updatedPreferences = await storage.updatePreference({
          ...existingPreferences,
          categories: preferenceData.categories
        });
        return res.status(200).json(updatedPreferences);
      }
      
      const preferences = await storage.createPreference(preferenceData);
      return res.status(201).json(preferences);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  // Destinations routes
  app.get('/api/destinations', async (req, res) => {
    try {
      const destinations = await storage.getDestinations();
      return res.status(200).json(destinations);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/destinations/:id', async (req, res) => {
    try {
      const destinationId = parseInt(req.params.id);
      if (isNaN(destinationId)) {
        return res.status(400).json({ error: 'Invalid destination ID' });
      }
      
      const destination = await storage.getDestination(destinationId);
      
      if (!destination) {
        return res.status(404).json({ error: 'Destination not found' });
      }
      
      return res.status(200).json(destination);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  // Itineraries routes
  app.get('/api/itineraries', async (req, res) => {
    try {
      const itineraries = await storage.getItineraries();
      return res.status(200).json(itineraries);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/itineraries/recommendations', async (req, res) => {
    try {
      const { categories } = req.query;
      
      if (!categories || !Array.isArray(categories)) {
        return res.status(400).json({ error: 'Categories must be provided as an array' });
      }
      
      const itineraries = await storage.getRecommendedItineraries(categories as string[]);
      return res.status(200).json(itineraries);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/itineraries/:id', async (req, res) => {
    try {
      const itineraryId = parseInt(req.params.id);
      if (isNaN(itineraryId)) {
        return res.status(400).json({ error: 'Invalid itinerary ID' });
      }
      
      const itinerary = await storage.getItinerary(itineraryId);
      
      if (!itinerary) {
        return res.status(404).json({ error: 'Itinerary not found' });
      }
      
      // Increment view count
      await storage.updateItineraryViewCount(itineraryId);
      
      return res.status(200).json(itinerary);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/users/:userId/itineraries', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const itineraries = await storage.getItinerariesByUserId(userId);
      return res.status(200).json(itineraries);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/itineraries', async (req, res) => {
    try {
      const itineraryData = insertItinerarySchema.parse(req.body);
      
      // Check if user exists
      const user = await storage.getUser(itineraryData.userId);
      if (!user) {
        return res.status(404).json({ error: 'User not found' });
      }
      
      const itinerary = await storage.createItinerary(itineraryData);
      return res.status(201).json(itinerary);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  // Days routes
  app.get('/api/itineraries/:itineraryId/days', async (req, res) => {
    try {
      const itineraryId = parseInt(req.params.itineraryId);
      if (isNaN(itineraryId)) {
        return res.status(400).json({ error: 'Invalid itinerary ID' });
      }
      
      const days = await storage.getDaysByItineraryId(itineraryId);
      return res.status(200).json(days);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/itineraries/:itineraryId/days', async (req, res) => {
    try {
      const itineraryId = parseInt(req.params.itineraryId);
      if (isNaN(itineraryId)) {
        return res.status(400).json({ error: 'Invalid itinerary ID' });
      }
      
      const dayData = insertDaySchema.parse({ ...req.body, itineraryId });
      
      // Check if itinerary exists
      const itinerary = await storage.getItinerary(itineraryId);
      if (!itinerary) {
        return res.status(404).json({ error: 'Itinerary not found' });
      }
      
      const day = await storage.createDay(dayData);
      return res.status(201).json(day);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  // Activities routes
  app.get('/api/days/:dayId/activities', async (req, res) => {
    try {
      const dayId = parseInt(req.params.dayId);
      if (isNaN(dayId)) {
        return res.status(400).json({ error: 'Invalid day ID' });
      }
      
      const activities = await storage.getActivitiesByDayId(dayId);
      return res.status(200).json(activities);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/days/:dayId/activities', async (req, res) => {
    try {
      const dayId = parseInt(req.params.dayId);
      if (isNaN(dayId)) {
        return res.status(400).json({ error: 'Invalid day ID' });
      }
      
      const activityData = insertActivitySchema.parse({ ...req.body, dayId });
      
      const activity = await storage.createActivity(activityData);
      return res.status(201).json(activity);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  // Bookmarks routes
  app.get('/api/users/:userId/bookmarks', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const bookmarks = await storage.getBookmarksByUserId(userId);
      
      // Get the actual itineraries
      const itineraryPromises = bookmarks.map(bookmark => 
        storage.getItinerary(bookmark.itineraryId)
      );
      
      const itineraries = await Promise.all(itineraryPromises);
      
      return res.status(200).json(itineraries.filter(Boolean));
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/bookmarks', async (req, res) => {
    try {
      const bookmarkData = insertBookmarkSchema.parse(req.body);
      
      // Check if bookmark already exists
      const existingBookmark = await storage.getBookmarkByUserAndItinerary(
        bookmarkData.userId, 
        bookmarkData.itineraryId
      );
      
      if (existingBookmark) {
        return res.status(409).json({ error: 'Bookmark already exists' });
      }
      
      const bookmark = await storage.createBookmark(bookmarkData);
      return res.status(201).json(bookmark);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  app.delete('/api/bookmarks/:id', async (req, res) => {
    try {
      const bookmarkId = parseInt(req.params.id);
      if (isNaN(bookmarkId)) {
        return res.status(400).json({ error: 'Invalid bookmark ID' });
      }
      
      const success = await storage.deleteBookmark(bookmarkId);
      
      if (!success) {
        return res.status(404).json({ error: 'Bookmark not found' });
      }
      
      return res.status(204).end();
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  // Follows routes
  app.get('/api/users/:userId/followers', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const followers = await storage.getFollowersByUserId(userId);
      
      // Don't return passwords
      const followersWithoutPasswords = followers.map(follower => {
        const { password, ...userWithoutPassword } = follower;
        return userWithoutPassword;
      });
      
      return res.status(200).json(followersWithoutPasswords);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.get('/api/users/:userId/following', async (req, res) => {
    try {
      const userId = parseInt(req.params.userId);
      if (isNaN(userId)) {
        return res.status(400).json({ error: 'Invalid user ID' });
      }
      
      const following = await storage.getFollowingByUserId(userId);
      
      // Don't return passwords
      const followingWithoutPasswords = following.map(follow => {
        const { password, ...userWithoutPassword } = follow;
        return userWithoutPassword;
      });
      
      return res.status(200).json(followingWithoutPasswords);
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  app.post('/api/follows', async (req, res) => {
    try {
      const followData = insertFollowSchema.parse(req.body);
      
      // Check if follow already exists
      const existingFollow = await storage.getFollowByUserIds(
        followData.followerId, 
        followData.followingId
      );
      
      if (existingFollow) {
        return res.status(409).json({ error: 'Follow relationship already exists' });
      }
      
      const follow = await storage.createFollow(followData);
      return res.status(201).json(follow);
    } catch (err) {
      return handleZodError(err, res);
    }
  });

  app.delete('/api/follows/:id', async (req, res) => {
    try {
      const followId = parseInt(req.params.id);
      if (isNaN(followId)) {
        return res.status(400).json({ error: 'Invalid follow ID' });
      }
      
      const success = await storage.deleteFollow(followId);
      
      if (!success) {
        return res.status(404).json({ error: 'Follow relationship not found' });
      }
      
      return res.status(204).end();
    } catch (err) {
      return res.status(500).json({ error: 'An unexpected error occurred' });
    }
  });

  return httpServer;
}
