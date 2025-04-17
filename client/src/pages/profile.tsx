import { useState } from "react";
import { useParams, Link } from "wouter";
import { useQuery } from "@tanstack/react-query";
import { Navbar } from "@/components/layout/navbar";
import { Footer } from "@/components/layout/footer";
import { ItineraryCard } from "@/components/itinerary-card";
import { UserCard } from "@/components/user-card";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Skeleton } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";
import { sampleItineraries, communityMembers, travelCategories } from "@/lib/map-utils";
import { MapPin, Calendar, Briefcase, Globe, Users, BookmarkIcon } from "lucide-react";

export default function Profile() {
  const { id } = useParams();
  const userId = parseInt(id || "1");
  
  // For demonstration purposes, using the first user
  const profileUser = {
    id: userId,
    name: "Sarah Thompson",
    email: "sarah@example.com",
    bio: "Adventure enthusiast and photography lover. I've visited 23 countries and counting! Always looking for the next great journey.",
    location: "San Francisco, USA",
    profileImage: "https://images.unsplash.com/photo-1534528741775-53994a69daeb?ixlib=rb-1.2.1&auto=format&fit=crop&w=256&q=80",
    joinDate: "January 2020",
    tripsCount: 15
  };

  const isCurrentUser = true; // In a real app, this would check if profile ID matches logged-in user ID

  const { data: userItineraries, isLoading: isLoadingItineraries } = useQuery({
    queryKey: [`/api/users/${userId}/itineraries`],
    enabled: false, // Disable real API call for now
  });

  const { data: bookmarkedItineraries, isLoading: isLoadingBookmarks } = useQuery({
    queryKey: [`/api/users/${userId}/bookmarks`],
    enabled: false, // Disable real API call for now
  });

  const { data: followingUsers, isLoading: isLoadingFollowing } = useQuery({
    queryKey: [`/api/users/${userId}/following`],
    enabled: false, // Disable real API call for now
  });

  const userPreferences = ["beaches", "adventure", "cultural"];

  return (
    <div className="min-h-screen flex flex-col bg-gray-50">
      <Navbar user={profileUser} />
      
      <main className="flex-grow">
        {/* Profile Header */}
        <section className="relative bg-gray-900 text-white">
          <div className="absolute inset-0 overflow-hidden">
            <img 
              src="https://images.unsplash.com/photo-1500835556837-99ac94a94552?ixlib=rb-1.2.1&auto=format&fit=crop&w=1350&q=80" 
              alt="Travel background" 
              className="w-full h-full object-cover opacity-30" 
            />
          </div>
          <div className="relative max-w-7xl mx-auto py-16 px-4 sm:py-24 sm:px-6 lg:px-8">
            <div className="flex flex-col md:flex-row items-center">
              <Avatar className="h-32 w-32 border-4 border-white">
                <AvatarImage src={profileUser.profileImage} alt={profileUser.name} />
                <AvatarFallback>{profileUser.name.charAt(0)}</AvatarFallback>
              </Avatar>
              <div className="mt-6 md:mt-0 md:ml-8 text-center md:text-left">
                <h1 className="text-3xl font-bold font-serif">{profileUser.name}</h1>
                <div className="flex flex-wrap justify-center md:justify-start gap-4 mt-3">
                  <div className="flex items-center">
                    <MapPin className="h-4 w-4 mr-1" />
                    <span>{profileUser.location}</span>
                  </div>
                  <div className="flex items-center">
                    <Calendar className="h-4 w-4 mr-1" />
                    <span>Joined {profileUser.joinDate}</span>
                  </div>
                  <div className="flex items-center">
                    <Briefcase className="h-4 w-4 mr-1" />
                    <span>{profileUser.tripsCount} trips shared</span>
                  </div>
                </div>
                {isCurrentUser ? (
                  <Button className="mt-6" variant="outline">
                    Edit Profile
                  </Button>
                ) : (
                  <Button className="mt-6">
                    <Users className="h-4 w-4 mr-2" />
                    Follow
                  </Button>
                )}
              </div>
            </div>
          </div>
        </section>
        
        {/* Profile Content */}
        <section className="py-12 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
          <div className="grid grid-cols-1 lg:grid-cols-4 gap-8">
            {/* Sidebar */}
            <div className="lg:col-span-1">
              <Card>
                <CardHeader>
                  <CardTitle>About</CardTitle>
                </CardHeader>
                <CardContent>
                  <p className="text-gray-600">{profileUser.bio}</p>
                  
                  <div className="mt-6">
                    <h3 className="font-medium text-gray-900 mb-2">Travel Interests</h3>
                    <div className="flex flex-wrap gap-2">
                      {userPreferences.map(prefId => {
                        const category = travelCategories.find(cat => cat.id === prefId);
                        return category ? (
                          <Badge key={prefId} variant="secondary">
                            {category.name}
                          </Badge>
                        ) : null;
                      })}
                    </div>
                  </div>
                  
                  <div className="mt-6">
                    <h3 className="font-medium text-gray-900 mb-2">Stats</h3>
                    <div className="grid grid-cols-2 gap-4 text-sm">
                      <div>
                        <p className="text-gray-500">Itineraries</p>
                        <p className="font-semibold">{profileUser.tripsCount}</p>
                      </div>
                      <div>
                        <p className="text-gray-500">Followers</p>
                        <p className="font-semibold">245</p>
                      </div>
                      <div>
                        <p className="text-gray-500">Following</p>
                        <p className="font-semibold">128</p>
                      </div>
                      <div>
                        <p className="text-gray-500">Countries</p>
                        <p className="font-semibold">23</p>
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
              
              {isCurrentUser && (
                <Card className="mt-6">
                  <CardHeader>
                    <CardTitle>Quick Links</CardTitle>
                  </CardHeader>
                  <CardContent>
                    <div className="space-y-2">
                      <Button variant="outline" className="w-full justify-start">
                        <BookmarkIcon className="h-4 w-4 mr-2" />
                        Saved Itineraries
                      </Button>
                      <Button variant="outline" className="w-full justify-start">
                        <Users className="h-4 w-4 mr-2" />
                        My Network
                      </Button>
                      <Link href="/create-itinerary">
                        <Button variant="outline" className="w-full justify-start">
                          <svg xmlns="http://www.w3.org/2000/svg" className="h-4 w-4 mr-2" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
                          </svg>
                          Create Itinerary
                        </Button>
                      </Link>
                    </div>
                  </CardContent>
                </Card>
              )}
            </div>
            
            {/* Main Content */}
            <div className="lg:col-span-3">
              <Tabs defaultValue="itineraries">
                <TabsList className="w-full grid grid-cols-3">
                  <TabsTrigger value="itineraries">Itineraries</TabsTrigger>
                  <TabsTrigger value="saved">Saved</TabsTrigger>
                  <TabsTrigger value="following">Following</TabsTrigger>
                </TabsList>
                
                <TabsContent value="itineraries" className="mt-6">
                  {isLoadingItineraries ? (
                    <div className="grid gap-6 sm:grid-cols-2">
                      {Array(4).fill(0).map((_, i) => (
                        <div key={i} className="flex flex-col rounded-lg shadow-lg overflow-hidden">
                          <Skeleton className="h-48 w-full" />
                          <div className="flex-1 bg-white p-6 flex flex-col justify-between">
                            <div className="flex-1">
                              <Skeleton className="h-4 w-20 mb-2" />
                              <Skeleton className="h-6 w-3/4 mb-3" />
                              <Skeleton className="h-4 w-full mb-2" />
                              <Skeleton className="h-4 w-2/3" />
                            </div>
                            <div className="mt-6 flex items-center">
                              <Skeleton className="h-10 w-10 rounded-full" />
                              <div className="ml-3 flex-1">
                                <Skeleton className="h-4 w-24 mb-1" />
                                <Skeleton className="h-3 w-32" />
                              </div>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : sampleItineraries.length > 0 ? (
                    <div className="grid gap-6 sm:grid-cols-2">
                      {sampleItineraries.map(itinerary => (
                        <ItineraryCard
                          key={itinerary.id}
                          id={itinerary.id}
                          title={itinerary.title}
                          destination={itinerary.destination}
                          description={itinerary.description}
                          coverImage={itinerary.coverImage}
                          user={itinerary.user}
                          rating={itinerary.rating}
                          category={itinerary.category}
                          categoryColor={itinerary.categoryColor as any}
                          createdAt={itinerary.createdAt}
                          viewCount={itinerary.viewCount}
                        />
                      ))}
                    </div>
                  ) : (
                    <div className="text-center py-12 bg-white rounded-lg shadow">
                      <Globe className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                      <h3 className="text-lg font-medium text-gray-900 mb-2">No itineraries yet</h3>
                      <p className="text-gray-500 mb-6">
                        {isCurrentUser 
                          ? "Share your travel experiences by creating your first itinerary"
                          : "This user hasn't shared any itineraries yet"}
                      </p>
                      {isCurrentUser && (
                        <Link href="/create-itinerary">
                          <Button>Create Itinerary</Button>
                        </Link>
                      )}
                    </div>
                  )}
                  
                  {sampleItineraries.length > 0 && (
                    <div className="mt-6 text-center">
                      <Button variant="outline">Load More</Button>
                    </div>
                  )}
                </TabsContent>
                
                <TabsContent value="saved" className="mt-6">
                  {isLoadingBookmarks ? (
                    <div className="grid gap-6 sm:grid-cols-2">
                      {Array(2).fill(0).map((_, i) => (
                        <div key={i} className="flex flex-col rounded-lg shadow-lg overflow-hidden">
                          <Skeleton className="h-48 w-full" />
                          <div className="flex-1 bg-white p-6 flex flex-col justify-between">
                            <div className="flex-1">
                              <Skeleton className="h-4 w-20 mb-2" />
                              <Skeleton className="h-6 w-3/4 mb-3" />
                              <Skeleton className="h-4 w-full mb-2" />
                              <Skeleton className="h-4 w-2/3" />
                            </div>
                            <div className="mt-6 flex items-center">
                              <Skeleton className="h-10 w-10 rounded-full" />
                              <div className="ml-3 flex-1">
                                <Skeleton className="h-4 w-24 mb-1" />
                                <Skeleton className="h-3 w-32" />
                              </div>
                            </div>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="text-center py-12 bg-white rounded-lg shadow">
                      <BookmarkIcon className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                      <h3 className="text-lg font-medium text-gray-900 mb-2">No saved itineraries</h3>
                      <p className="text-gray-500 mb-6">
                        {isCurrentUser 
                          ? "Bookmark itineraries you love to save them for later"
                          : "This user hasn't saved any itineraries"}
                      </p>
                      {isCurrentUser && (
                        <Link href="/itineraries">
                          <Button>Explore Itineraries</Button>
                        </Link>
                      )}
                    </div>
                  )}
                </TabsContent>
                
                <TabsContent value="following" className="mt-6">
                  {isLoadingFollowing ? (
                    <div className="grid gap-6 sm:grid-cols-2">
                      {Array(4).fill(0).map((_, i) => (
                        <Card key={i} className="overflow-hidden">
                          <CardContent className="p-6">
                            <div className="flex items-center">
                              <Skeleton className="h-16 w-16 rounded-full" />
                              <div className="ml-4">
                                <Skeleton className="h-5 w-32 mb-2" />
                                <Skeleton className="h-4 w-24 mb-1" />
                                <Skeleton className="h-4 w-20" />
                              </div>
                            </div>
                          </CardContent>
                          <div className="border-t border-gray-200 bg-gray-50 px-6 py-4">
                            <Skeleton className="h-4 w-full mb-3" />
                            <Skeleton className="h-9 w-full" />
                          </div>
                        </Card>
                      ))}
                    </div>
                  ) : communityMembers.length > 0 ? (
                    <div className="grid gap-6 sm:grid-cols-2">
                      {communityMembers.map(member => (
                        <UserCard
                          key={member.id}
                          id={member.id}
                          name={member.name}
                          location={member.location}
                          tripsCount={member.tripsCount}
                          profileImage={member.profileImage}
                          topDestinations={member.topDestinations}
                        />
                      ))}
                    </div>
                  ) : (
                    <div className="text-center py-12 bg-white rounded-lg shadow">
                      <Users className="h-12 w-12 text-gray-400 mx-auto mb-4" />
                      <h3 className="text-lg font-medium text-gray-900 mb-2">Not following anyone yet</h3>
                      <p className="text-gray-500 mb-6">
                        {isCurrentUser 
                          ? "Follow travelers to see their latest itineraries and updates"
                          : "This user isn't following anyone yet"}
                      </p>
                      {isCurrentUser && (
                        <Link href="/community">
                          <Button>Discover Travelers</Button>
                        </Link>
                      )}
                    </div>
                  )}
                  
                  {communityMembers.length > 0 && (
                    <div className="mt-6 text-center">
                      <Button variant="outline">View All</Button>
                    </div>
                  )}
                </TabsContent>
              </Tabs>
            </div>
          </div>
        </section>
      </main>
      
      <Footer />
    </div>
  );
}
