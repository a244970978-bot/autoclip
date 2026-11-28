#import <Foundation/Foundation.h>
#import <Vision/Vision.h>
#import <ImageIO/ImageIO.h>
int main(int argc,const char**argv){@autoreleasepool{for(int i=1;i<argc;i++){@autoreleasepool{
 NSURL *url=[NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[i]]];
 CGImageSourceRef src=CGImageSourceCreateWithURL((__bridge CFURLRef)url,NULL); if(!src)return 2;
 CGImageRef img=CGImageSourceCreateImageAtIndex(src,0,NULL);CFRelease(src);if(!img)return 3;
 VNImageRequestHandler *h=[[VNImageRequestHandler alloc]initWithCGImage:img options:@{}];
 VNDetectFaceRectanglesRequest *faces=[VNDetectFaceRectanglesRequest new];
 VNDetectHumanBodyPoseRequest *poses=[VNDetectHumanBodyPoseRequest new];
 NSError *err=nil;BOOL ok=[h performRequests:@[faces,poses] error:&err];CGImageRelease(img);
 NSMutableArray *F=[NSMutableArray array],*B=[NSMutableArray array];
 if(ok){
 for(VNFaceObservation *f in faces.results){CGRect r=f.boundingBox;if(f.confidence>=.65)[F addObject:@[@(CGRectGetMidX(r)),@(1-CGRectGetMidY(r)),@(r.size.width),@(r.size.height)]];}
 for(VNHumanBodyPoseObservation *body in poses.results){VNRecognizedPoint *l=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameLeftShoulder error:nil];VNRecognizedPoint *r=[body recognizedPointForJointName:VNHumanBodyPoseObservationJointNameRightShoulder error:nil];if(l.confidence>.25 && r.confidence>.25)[B addObject:@[@((l.location.x+r.location.x)/2),@(1-(l.location.y+r.location.y)/2),@(fabs(l.location.x-r.location.x))]];}
 }
 NSData *d=[NSJSONSerialization dataWithJSONObject:@{@"ok":@(ok),@"faces":F,@"shoulders":B} options:0 error:nil];fwrite(d.bytes,1,d.length,stdout);putchar('\n');
}}}return 0;}
